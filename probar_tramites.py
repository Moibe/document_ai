"""Prueba sin red de los documentos de trámite: reglas, armado de la respuesta y endpoints.

    python probar_tramites.py

Corre los endpoints REALES sustituyendo solo la llamada a Document AI y el clasificador,
así que no necesita credenciales. Todas las personas y cuentas son ficticias. No mide qué
tan bien lee el modelo: eso solo se ve con fotos.
"""
import asyncio
import io
import logging
import os
import sys
import tempfile
import unittest

RAIZ = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, RAIZ)
logging.disable(logging.CRITICAL)
# Antes de importar app: uso.py lee RAD_DB al importarse.
os.environ["RAD_DB"] = os.path.join(tempfile.mkdtemp(prefix="rad_tramites_"), "rad.db")

from fastapi.testclient import TestClient
from PIL import Image

import app as app_rad
import clasificador
import codigos
import comprobaciones as cp
import foto
import funciones
import tramites
import uso
from ine import digito_verificador_curp

LLAVE = {"X-API-Key": uso.crear_llave("pruebas")["llave"]}
CLIENTE = TestClient(app_rad.app, raise_server_exceptions=False)


def curp(b17):
    return b17 + str(digito_verificador_curp(b17))


def clabe(b17):
    return b17 + str(cp.digito_control_clabe(b17))


CURP_EL, CURP_ELLA = curp("QURE380814HJCNBV0"), curp("QUNC690503MJCNXR0")

NACIMIENTO = {
    "nombres": "MARÍA DEL CARMEN", "primer_apellido": "QUINTANILLA", "segundo_apellido": "NÚÑEZ", "sexo": "MUJER",
    "fecha_nacimiento": "03/05/1969", "lugar_nacimiento": "ZAPOPAN, JALISCO", "curp": CURP_ELLA,
    "progenitor_1_nombre": "EVARISTO QUINTANILLA ROBLEDO", "progenitor_1_curp": CURP_EL,
    "progenitor_2_nombre": "OFELIA NÚÑEZ BARRAGÁN", "entidad_registro": "JALISCO", "numero_acta": "00418",
    "fecha_registro": "21 DE MAYO DE 1969"}
DEFUNCION = {
    "nombres": "EVARISTO", "primer_apellido": "QUINTANILLA", "segundo_apellido": "ROBLEDO", "sexo": "HOMBRE",
    "fecha_nacimiento": "14/08/1938", "curp": CURP_EL, "fecha_defuncion": "09/03/2026", "fecha_registro": "10/03/2026"}
CERTIFICADO = {
    "folio": "260145873", "nombres": "Evaristo", "primer_apellido": "Quintanilla", "segundo_apellido": "Robledo",
    "curp": CURP_EL, "sexo": "HOMBRE", "estado_civil": "Casado(a)", "fecha_nacimiento": "14 / 08 / 1938",
    "fecha_defuncion": "09/03/2026", "causas_defuncion": ["Choque séptico", "Neumonía"]}
LICENCIA = {
    "nombre_completo": "EVARISTO QUINTANILLA ROBLEDO", "curp": CURP_EL, "numero_licencia": "J04418827",
    "fecha_expedicion": "18/06/2024", "vigencia": "18/06/2028", "entidad": "GOBIERNO DEL ESTADO DE JALISCO"}
CARATULA = {
    "titular": "MARÍA DEL CARMEN QUINTANILLA NÚÑEZ", "rfc": "QUNC-690503-AB1", "banco": "BBVA México",
    "clabe": "012 320 01539284716 8", "fecha_documento": "01/NOV/2026 - 30/NOV/2026"}
TITULOS = {"acta_nacimiento": "ACTA DE NACIMIENTO", "acta_defuncion": "ACTA DE DEFUNCIÓN", "licencia": "LICENCIA"}


def documento(campos, texto=None, titulo=""):
    """Lo que devolvería Document AI: las entidades y el texto que las contiene."""
    entidades = [{"type": c, "mentionText": v} for c, x in campos.items() for v in (x if isinstance(x, list) else [x])]
    return {"entities": entidades,
            "text": texto if texto is not None else "\n".join([titulo, *(e["mentionText"] for e in entidades)])}


def armar(clave, campos, texto=None, lado=None, **cambios):
    campos = {k: v for k, v in {**campos, **cambios}.items() if v is not None}
    r = tramites.armar_respuesta(clave, documento(campos, texto, TITULOS.get(clave, "")), lado)
    return codigos.de_extraccion(r).codigo, r


class Reglas(unittest.TestCase):
    def test_fechas(self):
        for texto, iso in {
            "30/11/2026": "2026-11-30", "14 / 08 / 1938": "1938-08-14", "2026-11-30": "2026-11-30",
            "30-NOV-2026": "2026-11-30", "5 de marzo del 1950": "1950-03-05", "1° DE ENERO DE 1960": "1960-01-01",
            "CINCO DE MARZO DE MIL NOVECIENTOS CINCUENTA": "1950-03-05",
            "TREINTA Y UNO DE MAYO DE MIL NOVECIENTOS SETENTA Y OCHO": "1978-05-31",
            "VEINTISÉIS DE JUNIO DE DOS MIL CINCO": "2005-06-26",
            "5 (CINCO) DE MARZO DE 1950 HORA: 10:30": "1950-03-05", "DÍA 05 MES 03 AÑO 1950": "1950-03-05",
        }.items():
            self.assertEqual(cp.leer_fecha(texto).iso, iso, texto)
        for texto in ("30/02/1950", "31 DE ABRIL DE 1978", "12/13/2020"):
            self.assertEqual(cp.leer_fecha(texto), (None, "inexistente"), texto)
        for texto in ("18/06/20", "SE IGNORA", "2024", "01/NO", "3002024"):
            self.assertEqual(cp.leer_fecha(texto), (None, "ilegible"), texto)
        self.assertEqual(cp.leer_fecha("01/NOV/2026-30/NOV/2026", ultima=True).iso, "2026-11-30")

    def test_etiquetas(self):
        for e in ("PRIMER Y SEGUNDO APELLIDO", "Nombre(s), primer y segundo apellido", "Nombre(s)", "CURP",
                  "Clave Única de Registro de Población", "Fecha de nacimiento", "Parentesco con el fallecido(a)"):
            self.assertTrue(cp.es_etiqueta(e), e)
        for d in ("DE LA O", "LIBRADO PRIMO", "MARÍA DEL CARMEN", "CASADO", "0", "JUAN PADRE", "HIJA"):
            self.assertFalse(cp.es_etiqueta(d), d)
        self.assertEqual(cp.quitar_etiqueta_de_nombre("Nombre(s) ROBERTO"), "ROBERTO")
        self.assertEqual(cp.quitar_etiqueta_de_nombre("NOMBREDEDIOS SOTO"), "NOMBREDEDIOS SOTO")

    def test_curp(self):
        def rev(c, **k):
            r = cp.Revision(); cp.revisar_curp(r, c, **k); return r.resultado()
        ella = ("QUINTANILLA", "NÚÑEZ", "MARÍA DEL CARMEN")
        self.assertTrue(rev(CURP_ELLA, partes=ella, sexo="FEMENINO", nacimiento="1969-05-03")["ok"])
        self.assertTrue(rev(curp("CUXL800101HDFRXS0"), partes=("DE LA CRUZ", None, "LUIS"))["ok"])  # un solo apellido
        self.assertTrue(rev(CURP_EL, completo="QUINTANILLA ROBLEDO EVARISTO")["ok"])
        for k in (dict(partes=("QUINTANILLA", "NOREZ", "MARÍA DEL CARMEN")), dict(sexo="HOMBRE"),
                  dict(nacimiento="1969-05-04"), dict(completo="OFELIA NÚÑEZ BARRAGÁN")):
            self.assertFalse(rev(CURP_ELLA, **k)["ok"], k)
        self.assertFalse(rev(CURP_ELLA, partes=("QUINTANILLA", None, "CARMEN"))["completo"])  # falta el segundo
        self.assertFalse(rev(CURP_ELLA[:17] + str((int(CURP_ELLA[17]) + 1) % 10))["ok"])
        self.assertEqual(cp.fecha_de_curp(curp("AAAA240315HDFBCD0")), "1924-03-15")
        self.assertEqual(cp.fecha_de_curp(curp("AAAA240315HDFBCDA")), "2024-03-15")

    def test_corregir(self):
        self.assertEqual(cp.corregir_curp(CURP_ELLA[:16] + "OO"), CURP_ELLA)
        self.assertIsNone(cp.corregir_curp(CURP_ELLA))
        self.assertIsNone(cp.corregir_curp("QUNC69O5O3MJCNXR01"))  # ni corregida cumple el dígito
        self.assertEqual(cp.corregir_rfc("QUNC690503ABO"), "QUNC690503AB0")
        self.assertIsNone(cp.corregir_rfc("QUNC690503AB1"))

    def test_rfc_y_clabe(self):
        for r in ("QUNC690503AB1", "XAXX010101000", "ABC010203AB9", "Ñ&A010203ABA"):
            self.assertTrue(cp.rfc_valido(r), r)
        for r in ("EEIL000000XX0", "QUNC691303AB1", "QUNC690503", "690503QUNCAB1"):
            self.assertFalse(cp.rfc_valido(r), r)

        def rev(c, b):
            r = cp.Revision(); cp.revisar_clabe(r, c, b); return r
        bbva = clabe("01232001539284716")
        self.assertEqual(clabe("03218000011835971"), "032180000118359719")  # ejemplo público conocido
        self.assertFalse(rev(bbva, "BBVA Bancomer, S.A.").discrepancias + rev(bbva, "BBVA").sin_verificar)
        self.assertTrue(rev(bbva, "Banorte").discrepancias)
        self.assertTrue(rev(bbva[:-1] + str((int(bbva[-1]) + 1) % 10), "BBVA").discrepancias)
        self.assertTrue(rev(bbva[:-1], "BBVA").discrepancias)
        for banco in (None, "Banco Ejemplo"):  # no se acusa lo que no se puede saber
            self.assertTrue(rev(bbva, banco).sin_verificar and not rev(bbva, banco).discrepancias)
        self.assertFalse(rev(clabe("05832001539284716"), "Hey Banco").discrepancias)
        self.assertTrue(rev(clabe("64618001539284716"), "Cuenca").sin_verificar)


class Armado(unittest.TestCase):
    def test_completos(self):
        for clave, campos in (("acta_nacimiento", NACIMIENTO), ("acta_defuncion", DEFUNCION),
                              ("certificado_defuncion", CERTIFICADO), ("licencia", LICENCIA),
                              ("caratula_bancaria", CARATULA)):
            codigo, r = armar(clave, campos)
            self.assertEqual(codigo, 200, (clave, r))
            self.assertEqual(set(r["datos"]), set(campos))
        self.assertEqual(armar("licencia", LICENCIA)[1]["datos"]["entidad"], "JALISCO")
        self.assertEqual(armar("caratula_bancaria", CARATULA)[1]["datos"]["clabe"], "012320015392847168")
        datos = armar("certificado_defuncion", CERTIFICADO)[1]["datos"]
        self.assertEqual((datos["estado_civil"], datos["causas_defuncion"]), ("Casado", ["Choque séptico", "Neumonía"]))

    def test_etiqueta_como_dato(self):
        codigo, r = armar("acta_nacimiento", NACIMIENTO, progenitor_1_nombre="PRIMER Y SEGUNDO APELLIDO",
                          progenitor_2_nombre="Nombre(s), primer y segundo apellido", progenitor_1_curp="CURP")
        self.assertFalse({"progenitor_1_nombre", "progenitor_2_nombre", "progenitor_1_curp"} & set(r["datos"]))
        self.assertEqual(armar("acta_nacimiento", NACIMIENTO, nombres="Nombre(s)")[0], 212)

    def test_principal_faltante_nunca_200(self):
        for clave, campos in (("acta_nacimiento", NACIMIENTO), ("acta_defuncion", DEFUNCION),
                              ("certificado_defuncion", CERTIFICADO), ("licencia", LICENCIA),
                              ("caratula_bancaria", CARATULA)):
            for campo in tramites.TIPOS[clave].principales:
                for vacio in (None, "", "---"):
                    codigo, r = armar(clave, campos, **{campo: vacio})
                    self.assertEqual(codigo, 212, (clave, campo, r))
                    self.assertTrue(any(s.startswith(campo) for s in r["validacion"]["sin_verificar"]))
                    self.assertNotIn(campo, r["datos"])

    def test_curp_no_impresa_o_no_leida(self):
        base = "\n".join(v for k, v in NACIMIENTO.items() if "curp" not in k)
        for texto, lado, impresa in (("ACTA DE NACIMIENTO\n" + base, None, False),
                                     ("ACTA DE NACIMIENTO\nCURP\n" + base, None, True),
                                     (base, None, True),                              # recorte sin encabezado
                                     ("ACTA DE NACIMIENTO\n" + base, 500, True)):    # foto muy chica
            _, r = armar("acta_nacimiento", NACIMIENTO, texto, lado, curp=None, progenitor_1_curp=None)
            self.assertEqual(r["datos"].get("no_impresos"), None if impresa else ["curp"], texto[:30])
            self.assertIn("curp (no se pudo leer)" if impresa else "curp (el documento no la trae impresa)",
                          r["validacion"]["sin_verificar"])
        self.assertNotIn("no_impresos", armar("certificado_defuncion", CERTIFICADO, curp=None)[1]["datos"])

    def test_fechas(self):
        self.assertEqual(armar("acta_defuncion", DEFUNCION, fecha_registro="08/03/2026")[0], 210)
        codigo, r = armar("acta_defuncion", DEFUNCION, fecha_defuncion="30/02/2026")
        self.assertEqual(codigo, 210); self.assertNotIn("fecha_defuncion", r["datos"])
        self.assertEqual(armar("licencia", LICENCIA, vigencia="18/06/2023")[0], 210)
        codigo, r = armar("licencia", LICENCIA, vigencia="PERMANENTE")
        self.assertEqual(codigo, 200); self.assertNotIn("vigencia", r["datos"])
        self.assertEqual(armar("licencia", LICENCIA, vigencia="18/06/20")[0], 211)

    def test_inventado_y_corregido(self):
        texto = "\n".join(v for k, v in LICENCIA.items() if k != "numero_licencia")
        codigo, r = armar("licencia", LICENCIA, texto)
        self.assertEqual(codigo, 211); self.assertNotIn("numero_licencia", r["datos"])
        codigo, r = armar("acta_nacimiento", NACIMIENTO, curp=CURP_ELLA[:16] + "OO")
        self.assertEqual((codigo, r["datos"]["curp"]), (211, CURP_ELLA))
        self.assertEqual(armar("licencia", LICENCIA, lado=500)[0], 211)
        self.assertEqual(armar("acta_defuncion", DEFUNCION, nombres=["EVARISTO", "RAMIRO"])[0], 211)


class Preparar(unittest.TestCase):
    def jpg(self, medidas, orientacion=None):
        exif = Image.Exif()
        if orientacion:
            exif[0x0112] = orientacion
        salida = io.BytesIO(); Image.new("RGB", medidas, "white").save(salida, "JPEG", exif=exif)
        return salida.getvalue()

    def test_foto(self):
        def medidas(f):
            return Image.open(io.BytesIO(f.contenido)).size
        chica = foto.preparar(self.jpg((600, 800)), "image/jpeg")
        self.assertEqual((medidas(chica), chica.lado_original), ((1800, 2400), 800))
        original = self.jpg((3024, 4032))
        self.assertIs(foto.preparar(original, "image/jpeg").contenido, original)
        self.assertEqual(medidas(foto.preparar(self.jpg((4032, 3024), 6), "image/jpeg")), (3024, 4032))
        reducida = foto.preparar(original, "image/jpeg", 1600)
        self.assertEqual((medidas(reducida), reducida.lado_original), ((1200, 1600), 4032))
        self.assertEqual(medidas(foto.preparar(self.jpg((600, 800)), "image/jpeg", 1600)), (1800, 2400))
        self.assertEqual(foto.preparar(b"%PDF-", "application/pdf"), (b"%PDF-", "application/pdf", None))
        self.assertEqual(foto.preparar(b"\xff\xd8\xffroto", "image/jpeg").contenido, b"\xff\xd8\xffroto")


class Endpoints(unittest.TestCase):
    NO_ES = {"acta_nacimiento": 230, "acta_defuncion": 231, "certificado_defuncion": 232, "licencia": 233,
             "caratula_bancaria": 234}
    CAMPOS = {"acta_nacimiento": NACIMIENTO, "acta_defuncion": DEFUNCION, "certificado_defuncion": CERTIFICADO,
              "licencia": LICENCIA, "caratula_bancaria": CARATULA}

    def setUp(self):
        self.veredicto, self.error = None, None
        originales = clasificador.clasificar_tramite, funciones._llama_document_ai

        async def clasificar(contenido, mime):
            return self.veredicto

        async def leer(contenido, mime, clave, **_):
            if self.error:
                raise self.error
            return {"document": documento(self.CAMPOS[clave], titulo=TITULOS.get(clave, ""))}
        clasificador.clasificar_tramite, funciones._llama_document_ai = clasificar, leer
        self.addCleanup(lambda: (setattr(clasificador, "clasificar_tramite", originales[0]),
                                 setattr(funciones, "_llama_document_ai", originales[1])))

    def enviar(self, clave, contenido=None, mime="image/jpeg", campo="image", llave=LLAVE):
        contenido = Preparar.jpg(None, (3000, 2000)) if contenido is None else contenido
        r = CLIENTE.post(f"/procesa_{clave}/", files={campo: ("a", contenido, mime)}, headers=llave)
        cuerpo = r.json()
        self.assertEqual(list(cuerpo)[:3], ["codigo", "estado", "mensaje"])
        return r.status_code, cuerpo

    def test_sobre(self):
        for clave, no_es in self.NO_ES.items():
            self.veredicto = {"categoria": clave, "confianza": 0.99, "caracteres_leidos": 900}
            http, c = self.enviar(clave)
            self.assertEqual((http, c["codigo"]), (200, 200), c)
            self.assertEqual(list(c), ["codigo", "estado", "mensaje", "datos", "validacion", "avisos", "clasificacion"])
            for otra in [*self.NO_ES, "otro", "ine"]:
                if otra != clave:
                    self.veredicto = {"categoria": otra, "confianza": 0.99}
                    http, c = self.enviar(clave)
                    self.assertEqual((http, c["codigo"], "datos" in c), (200, no_es, False))
            self.veredicto = {"categoria": clasificador.CATEGORIA_BLANCO, "confianza": None}
            self.assertEqual(self.enviar(clave)[1]["codigo"], 221)
            self.assertEqual(self.enviar(clave, b"nada")[1]["codigo"], 222)
            self.assertEqual(self.enviar(clave, b"%PDF-1.4 /Encrypt 5 0 R startxref %%EOF", "application/pdf")[1]["codigo"], 223)
            self.assertEqual(self.enviar(clave, mime="text/plain")[0], 400)
            self.assertEqual(self.enviar(clave, llave={})[0], 401)
            self.assertEqual(self.enviar(clave, campo="otro")[0], 422)
            self.veredicto = {"categoria": clave, "confianza": 0.99}
            self.error = codigos.ErrorAPI(codigos.LIMITE_PAGINAS)
            c = self.enviar(clave)[1]
            self.assertEqual(c["codigo"], 224); self.assertNotIn("credencial", c["mensaje"])
            self.error = RuntimeError("x")
            self.assertEqual(self.enviar(clave)[0], 500)
            self.error = None

    def test_codigos_unicos(self):
        self.assertEqual(len({d.codigo for d in codigos.TODOS}), len(codigos.TODOS))
        categorias = {e["name"] for e in clasificador.esquema_tramites()["entityTypes"]}
        self.assertLessEqual(set(tramites.TIPOS), categorias)


if __name__ == "__main__":
    unittest.main()
