"""Documentos de trámite: acta de nacimiento, acta de defunción, certificado de
defunción, licencia para conducir y carátula bancaria.

Los cinco comparten todo menos los campos y las comprobaciones, así que viven en un
solo módulo: `TIPOS` describe cada uno (su processor, sus campos y qué se revisa) y
`armar_respuesta` arma la respuesta de cualquiera. Las reglas están en
`comprobaciones.py`.

Mismo sobre que /procesa_ine/, con los datos en `datos`. Llegan como fotos de celular
recortadas de una mesa, y de ahí salen dos cuidados que los otros documentos no
tienen:

  - Una casilla vacía o borrosa hace que el modelo devuelva la ETIQUETA como dato
    ('PRIMER Y SEGUNDO APELLIDO' en el nombre del progenitor). Se descarta aquí, sin
    confiar en que la descripción del campo baste.
  - Un valor que no se parece a nada de lo que leyó el OCR es un valor que el modelo
    inventó. Se descarta y se avisa.
"""
import logging
import re
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

import comprobaciones as cp
from ine import _sin_acentos, limpiar_texto

logger = logging.getLogger(__name__)

# Versión fijada a propósito: sin esto Google puede promover otra por default sin aviso
# y cambiar el comportamiento del endpoint de un día a otro. No es la misma que usan INE
# y pasaporte (v1.5-pro): medidas las dos con las hojas de prueba, esta acierta igual o
# más y responde en cerca de la mitad del tiempo.
VERSION = "pretrained-foundation-model-v3.5-2026-05-26"


class Tipo(NamedTuple):
    display_name: str
    processor_id: str
    descripcion: str
    campos: Tuple[Tuple[str, str], ...]      # (nombre, descripción para el modelo)
    principales: Tuple[str, ...]             # si falta alguno, nunca sale 200
    orden: Tuple[Tuple[str, str], ...]       # pares de fechas (antes, después)
    revisar: Callable[..., None]
    lado_minimo: int                         # px del lado largo de la foto para fiarse de los números
    # Una foto más grande se reduce a esto. En la licencia, a 4000 px el OCR toma el fondo de
    # seguridad por letras y pierde las fechas: medido, 5 de 5 completas a 1600 px contra 1 de
    # 5 a tamaño original. En las hojas reducir no cambió nada, así que se mandan como llegan.
    tope: Optional[int] = None


# --------------------------------------------------------------------------
# Comprobaciones propias de cada tipo
# --------------------------------------------------------------------------

def _revisar_persona(rev: cp.Revision, datos: Dict[str, Any], motivos: Dict[str, str]) -> None:
    """CURP del titular contra su nombre, sexo y fecha de nacimiento."""
    curp = datos.get("curp")
    if not curp or not cp.revisar_curp(
            rev, curp, nacimiento=datos.get("fecha_nacimiento"), sexo=datos.get("sexo"),
            partes=(datos.get("primer_apellido"), datos.get("segundo_apellido"), datos.get("nombres"))):
        return
    for campo in ("fecha_nacimiento", "sexo"):
        if not datos.get(campo):
            rev.falta(f"{campo} (curp): {motivos.get(campo, 'no se leyó')}")


def _revisar_nacimiento(rev, datos, motivos):
    _revisar_persona(rev, datos, motivos)
    for n in (1, 2):
        curp = datos.get(f"progenitor_{n}_curp")
        if curp:
            cp.revisar_curp(rev, curp, f"progenitor_{n}_curp", completo=datos.get(f"progenitor_{n}_nombre"))


def _revisar_licencia(rev, datos, motivos):
    if datos.get("curp"):
        cp.revisar_curp(rev, datos["curp"], completo=datos.get("nombre_completo"))


def _revisar_caratula(rev, datos, motivos):
    if datos.get("clabe"):
        cp.revisar_clabe(rev, datos["clabe"], datos.get("banco"))
    if datos.get("rfc"):
        if cp.rfc_valido(datos["rfc"]):
            rev.bien("rfc (formato)")
        else:
            rev.mal(f"rfc: '{datos['rfc']}' no tiene la forma de un RFC")


# --------------------------------------------------------------------------
# Los campos
# --------------------------------------------------------------------------

_REGISTRO = (
    ("entidad_registro", "Entidad federativa donde se registró el acta."),
    ("municipio_registro", "Municipio o alcaldía donde se registró el acta. Si solo viene la entidad, no lo devuelvas."),
    ("oficialia", "Número de la oficialía o juzgado del Registro Civil, con sus ceros a la izquierda."),
    ("libro", "Número del libro, con sus ceros a la izquierda."),
    ("numero_acta", "Número del acta, con sus ceros a la izquierda. No es el identificador electrónico ni el "
                    "número de certificado."),
    ("fecha_registro", "Fecha en que se registró o levantó el acta, tal como viene escrita. No es la fecha de "
                       "nacimiento, la de defunción ni la de expedición de la copia certificada."),
    ("identificador_electronico", "Identificador electrónico de la copia certificada: un número largo, de unos 20 "
                                  "dígitos. Las actas antiguas no lo traen."),
)

ACTA_NACIMIENTO = Tipo(
    "rad_acta_nacimiento", "d795de6402d47586",
    "Acta de nacimiento del Registro Civil de México, de formato nuevo o antiguo.",
    (
        ("nombres", "Nombres de pila de la persona registrada, sin sus apellidos."),
        ("primer_apellido", "Primer apellido de la persona registrada."),
        ("segundo_apellido", "Segundo apellido de la persona registrada."),
        ("sexo", "Sexo de la persona registrada, tal como viene escrito."),
        ("fecha_nacimiento", "Fecha de nacimiento de la persona registrada, tal como viene escrita, con número o con letra."),
        ("lugar_nacimiento", "Lugar de nacimiento de la persona registrada, completo."),
        ("curp", "CURP de la persona registrada: 18 letras y números. Las actas antiguas no la traen; no es la de "
                 "los padres."),
        ("progenitor_1_nombre", "Nombre completo del primer padre o madre que aparece en los datos de filiación."),
        ("progenitor_1_curp", "CURP del primer padre o madre: 18 letras y números. Casi siempre está en blanco."),
        ("progenitor_1_nacionalidad", "Nacionalidad del primer padre o madre."),
        ("progenitor_2_nombre", "Nombre completo del segundo padre o madre que aparece en los datos de filiación."),
        ("progenitor_2_curp", "CURP del segundo padre o madre: 18 letras y números. Casi siempre está en blanco."),
        ("progenitor_2_nacionalidad", "Nacionalidad del segundo padre o madre."),
        *_REGISTRO,
    ),
    ("nombres", "primer_apellido", "curp"),
    (("fecha_nacimiento", "fecha_registro"),),
    _revisar_nacimiento,
    700,
)

ACTA_DEFUNCION = Tipo(
    "rad_acta_defuncion", "93816e008e0d51d1",
    "Acta de defunción del Registro Civil de México, de formato nuevo o antiguo.",
    (
        ("nombres", "Nombres de pila de la persona fallecida, sin sus apellidos."),
        ("primer_apellido", "Primer apellido de la persona fallecida."),
        ("segundo_apellido", "Segundo apellido de la persona fallecida."),
        ("sexo", "Sexo de la persona fallecida, tal como viene escrito."),
        ("edad", "Edad de la persona fallecida, tal como viene escrita, por ejemplo 76 AÑOS."),
        ("estado_civil", "Estado civil de la persona fallecida."),
        ("nacionalidad", "Nacionalidad de la persona fallecida, no la de sus padres ni la de su cónyuge."),
        ("fecha_nacimiento", "Fecha de nacimiento de la persona fallecida, tal como viene escrita. Muchas actas no la traen."),
        ("curp", "CURP de la persona fallecida: 18 letras y números."),
        ("fecha_defuncion", "Fecha de la defunción, tal como viene escrita, con número o con letra."),
        ("lugar_defuncion", "Lugar donde ocurrió la defunción, completo."),
        ("folio_certificado_defuncion", "Número o folio del certificado de defunción que cita el acta."),
        ("conyuge_nombre", "Nombre completo del cónyuge de la persona fallecida. No es ninguno de sus padres."),
        ("declarante_nombre", "Nombre completo de quien declaró la defunción. No es el médico, un testigo ni el oficial "
                              "del Registro Civil."),
        ("declarante_parentesco", "Parentesco del declarante con la persona fallecida."),
        *_REGISTRO,
    ),
    ("nombres", "primer_apellido", "curp"),
    (("fecha_nacimiento", "fecha_defuncion"), ("fecha_defuncion", "fecha_registro")),
    _revisar_persona,
    700,
)

CERTIFICADO_DEFUNCION = Tipo(
    "rad_certificado_defuncion", "ffd7150ee27ce2c4",
    "Certificado de defunción de la Secretaría de Salud de México, impreso o llenado a mano.",
    (
        ("folio", "Folio del certificado, impreso arriba."),
        ("nombres", "Nombres de pila de la persona fallecida, sin sus apellidos."),
        ("primer_apellido", "Primer apellido de la persona fallecida."),
        ("segundo_apellido", "Segundo apellido de la persona fallecida."),
        ("curp", "CURP de la persona fallecida: 18 letras y números."),
        ("sexo", "Sexo de la persona fallecida, según la casilla marcada en el apartado SEXO. Responde solo una de "
                 "estas opciones: Hombre, Mujer, Se ignora. Si no hay ninguna marcada, no respondas."),
        ("nacionalidad", "Nacionalidad de la persona fallecida."),
        ("fecha_nacimiento", "Fecha de nacimiento de la persona fallecida, tal como viene escrita."),
        ("edad", "Edad cumplida de la persona fallecida, tal como viene escrita, con su unidad."),
        ("estado_civil", "Situación conyugal de la persona fallecida, según la casilla marcada en ese apartado. "
                         "Responde solo una de estas opciones: Soltero, Casado, Unión libre, Divorciado, Separado, "
                         "Viudo, Se ignora. Si no hay ninguna marcada, no respondas."),
        ("fecha_defuncion", "Fecha en que ocurrió la defunción, tal como viene escrita."),
        ("hora_defuncion", "Hora en que ocurrió la defunción, tal como viene escrita."),
        ("lugar_defuncion", "Domicilio donde ocurrió la defunción. Si está en blanco, la opción marcada en el sitio "
                            "donde ocurrió."),
        ("causas_defuncion", "Cada causa de la defunción escrita en las partes I y II, una por renglón: solo la "
                             "enfermedad o lesión, sin el inciso, el intervalo ni el código CIE."),
        ("informante_nombre", "Nombre completo del informante."),
        ("informante_parentesco", "Parentesco del informante con la persona fallecida."),
        ("certificante_nombre", "Nombre completo de quien certifica la defunción, normalmente un médico."),
        ("certificante_cedula", "Número de cédula profesional de quien certifica."),
    ),
    ("nombres", "primer_apellido", "curp"),
    (("fecha_nacimiento", "fecha_defuncion"),),
    _revisar_persona,
    700,
)

LICENCIA = Tipo(
    "rad_licencia", "e2b8a2f537321808",
    "Licencia para conducir expedida en cualquier entidad de México.",
    (
        ("nombre_completo", "Nombre completo del titular, con sus apellidos, en el orden en que viene impreso."),
        ("curp", "CURP del titular: 18 letras y números. Muchas licencias no la traen; no es el número de licencia "
                 "ni el RFC."),
        ("numero_licencia", "Número o folio de la licencia."),
        ("tipo", "Tipo o clase de la licencia, por ejemplo A AUTOMOVILISTA."),
        ("fecha_expedicion", "Fecha de expedición, tal como viene impresa."),
        ("vigencia", "Fecha en que vence la licencia, tal como viene impresa. Si dice PERMANENTE, devuelve esa palabra."),
        ("antiguedad", "Antigüedad del conductor o fecha de su primera licencia. Pocas licencias la traen."),
        ("entidad", "Entidad federativa que expide la licencia, solo su nombre."),
    ),
    ("nombre_completo", "curp"),
    (("fecha_expedicion", "vigencia"),),
    _revisar_licencia,
    1000,
    tope=1600,
)

CARATULA_BANCARIA = Tipo(
    "rad_caratula_bancaria", "31497b7834b047ad",
    "Carátula de contrato de una cuenta bancaria o estado de cuenta, de cualquier banco de México.",
    (
        ("titular", "Nombre completo del titular de la cuenta, persona o empresa. No es el banco ni el ejecutivo."),
        ("rfc", "RFC del titular de la cuenta: 12 o 13 letras y números. No es el RFC del banco."),
        ("clabe", "CLABE interbancaria: 18 dígitos, a veces separados con espacios. No es el número de cuenta ni el "
                  "de tarjeta."),
        ("banco", "Nombre del banco que lleva la cuenta, como en su logotipo o razón social."),
        ("numero_cuenta", "Número de cuenta. No es la CLABE, el número de cliente ni el de tarjeta."),
        ("tipo_cuenta", "Tipo de cuenta o nombre comercial del producto."),
        ("fecha_documento", "Fecha de corte o de expedición, tal como viene escrita. Si solo viene un periodo, el "
                            "periodo completo."),
    ),
    ("titular", "clabe"),
    (),
    _revisar_caratula,
    700,
)

# La llave es la categoría del clasificador (`clasificador.esquema_tramites`).
TIPOS: Dict[str, Tipo] = {
    "acta_nacimiento": ACTA_NACIMIENTO,
    "acta_defuncion": ACTA_DEFUNCION,
    "certificado_defuncion": CERTIFICADO_DEFUNCION,
    "licencia": LICENCIA,
    "caratula_bancaria": CARATULA_BANCARIA,
}

CAMPOS_LISTA = ("causas_defuncion",)
# Casillas que se marcan con una X: el dato no está escrito, así que el modelo lo infiere
# (method DERIVE) y solo se acepta si es una de las opciones del formulario. Pidiéndolo
# como texto devolvía la casilla misma ('☑').
_OPCIONES = {
    ("certificado_defuncion", "sexo"): ("Hombre", "Mujer", "Se ignora"),
    ("certificado_defuncion", "estado_civil"): (
        "Soltero", "Casado", "Unión libre", "Divorciado", "Separado", "Viudo", "Se ignora"),
}
_CAMPOS_NOMBRE = ("nombres", "primer_apellido", "segundo_apellido", "nombre_completo", "titular",
                  "progenitor_1_nombre", "progenitor_2_nombre", "conyuge_nombre", "declarante_nombre",
                  "informante_nombre", "certificante_nombre")
# Claves de forma rígida: se entregan sin los espacios y guiones con que vienen impresas.
_CAMPOS_COMPACTOS = ("curp", "progenitor_1_curp", "progenitor_2_curp", "rfc", "clabe")
_FECHAS = ("fecha_nacimiento", "fecha_registro", "fecha_defuncion", "fecha_expedicion", "vigencia",
           "fecha_documento")

# La etiqueta con que el documento anuncia el dato. Si falta el dato y la etiqueta no
# está en el texto, el papel no lo trae; si está, es que no se pudo leer.
_ETIQUETA_IMPRESA = {
    "curp": re.compile(r"\bC\.?\s?U\.?\s?R\.?\s?P\b|CLAVE\s+UNICA\s+(?:DE\s+)?REG"),
    "fecha_nacimiento": re.compile(r"NACIMIENTO|NACIO\b|NACID[OA]"),
}

# Con qué se comprueba que se ve la parte del documento donde iría ese dato. En un recorte
# sin encabezado tampoco se lee la etiqueta de la CURP, y eso no quiere decir que el acta
# no la traiga. Del certificado nunca se afirma: su formulario siempre la pide.
_TITULO = {
    "acta_nacimiento": re.compile(r"ACTA\s+DE\s+NACIMIENTO"),
    "acta_defuncion": re.compile(r"ACTA\s+DE\s+DEFUNCION"),
    "licencia": re.compile(r"LICENCIA"),
}

# Debajo de este parecido con lo que leyó el OCR, el valor se considera inventado. Entre
# este y el 1 es una lectura distinta de lo mismo (letra manuscrita): se entrega y se avisa.
PARECIDO_MINIMO = 0.6


def esquema(clave: str) -> Dict[str, Any]:
    """DocumentSchema del extractor de un tipo.

    Todo es OPTIONAL (nunca REQUIRED): marcar como obligatorio algo que el documento
    puede no traer empuja al modelo a inventarlo. Las fechas son `string` y no
    `datetime` porque vienen con letra, con mes abreviado o a mano, y porque una fecha
    imposible tiene que llegar aquí para poder reportarla.
    """
    tipo = TIPOS[clave]
    return {
        "displayName": tipo.display_name,
        "description": tipo.descripcion,
        "entityTypes": [{
            "name": "custom_extraction_document_type",
            "baseTypes": ["document"],
            "properties": [{
                "name": nombre, "valueType": "string",
                "method": "DERIVE" if (clave, nombre) in _OPCIONES else "EXTRACT",
                "occurrenceType": "OPTIONAL_MULTIPLE" if nombre in CAMPOS_LISTA else "OPTIONAL_ONCE",
                "description": descripcion if (clave, nombre) in _OPCIONES else
                descripcion + " Devuelve solo el dato, nunca el texto de la etiqueta: si está en blanco o no se "
                              "lee, no lo devuelvas.",
            } for nombre, descripcion in tipo.campos],
        }],
    }


# --------------------------------------------------------------------------
# Armado de la respuesta
# --------------------------------------------------------------------------

_ESTADOS = """Aguascalientes, Baja California Sur, Baja California, Campeche, Chiapas, Chihuahua,
Ciudad de México, Coahuila, Colima, Durango, Estado de México, Guanajuato, Guerrero, Hidalgo, Jalisco,
Michoacán, Morelos, Nayarit, Nuevo León, Oaxaca, Puebla, Querétaro, Quintana Roo, San Luis Potosí,
Sinaloa, Sonora, Tabasco, Tamaulipas, Tlaxcala, Veracruz, Yucatán, Zacatecas""".replace("\n", " ").split(", ")


def _solo_estado(valor: str) -> str:
    """'GOBIERNO DEL ESTADO DE JALISCO' -> 'JALISCO'. La licencia no imprime la entidad
    sola sino dentro del nombre de quien la expide. Lo que no se reconoce se queda como vino."""
    for estado in _ESTADOS:
        m = re.search(rf"\b{_sin_acentos(estado.upper())}\b", _sin_acentos(valor.upper()))
        if m and len(_sin_acentos(valor)) == len(valor):
            return valor[m.start():m.end()]
    return valor


def _limpiar(campo: str, crudo: Any) -> Optional[str]:
    """El valor listo para entregar, o None si no es un dato (vacío, guiones, etiqueta)."""
    valor = limpiar_texto(crudo)
    if not isinstance(valor, str) or cp.es_vacio(valor):
        return None
    # 'Nombre: JUAN' -> 'JUAN'
    antes, dos_puntos, despues = valor.partition(":")
    if dos_puntos and despues.strip() and cp.es_etiqueta(antes):
        valor = despues.strip()
    if campo in _CAMPOS_NOMBRE:
        valor = cp.quitar_etiqueta_de_nombre(valor)
    if cp.es_vacio(valor) or cp.es_etiqueta(valor):
        logger.info(f"Se descarta {campo}: es la etiqueta del formulario, no un dato.")
        return None
    if campo == "entidad":
        valor = _solo_estado(valor)
    if campo in _CAMPOS_COMPACTOS:
        valor = re.sub(r"[^A-Z0-9Ñ&]", "", valor.upper())
    return valor or None


def _parecido(valor: str, texto_pegado: str) -> float:
    """Qué tanto del valor está en el texto del OCR, de 0 a 1. Se compara contra el tramo
    del texto donde cae su mejor coincidencia, no contra el texto entero."""
    v = cp.pegado(valor)
    if not v or v in texto_pegado:
        return 1.0
    comparador = SequenceMatcher(None, texto_pegado, v, autojunk=False)
    m = comparador.find_longest_match(0, len(texto_pegado), 0, len(v))
    if not m.size:
        return 0.0
    inicio = max(0, m.a - m.b)
    return SequenceMatcher(None, texto_pegado[inicio:inicio + len(v)], v, autojunk=False).ratio()


def _opcion(opciones: Tuple[str, ...], valor: str) -> Optional[str]:
    """La opción del formulario que corresponde a lo que infirió el modelo ('CASADO(A)')."""
    v = cp.pegado(valor)
    return next((o for o in opciones if v.startswith(cp.pegado(o)[:-1])), None)


def armar_respuesta(clave: str, documento: Dict[str, Any], lado: Optional[int] = None) -> Dict[str, Any]:
    """
    Convierte el `document` de Document AI en `datos`, `validacion` y `avisos`. Un dato
    que no se leyó no aparece en `datos`. `lado` son los px del lado largo de la foto
    como llegó (None si era un PDF).
    """
    tipo = TIPOS[clave]
    texto = documento.get("text") or ""
    texto_plano = _sin_acentos(texto.upper())
    texto_pegado = cp.pegado(texto)
    palabras_leidas = set(cp.plano(texto).split())
    chica = bool(lado and lado < tipo.lado_minimo)
    avisos: List[str] = []
    rev = cp.Revision()
    motivos: Dict[str, str] = {}   # por qué falta cada campo que falta

    leidos: Dict[str, List[str]] = {}
    for entidad in documento.get("entities") or []:
        campo, crudo = entidad.get("type"), entidad.get("mentionText")
        valor = _limpiar(campo, crudo)
        if valor is None:
            continue
        if (clave, campo) in _OPCIONES:
            opcion = _opcion(_OPCIONES[clave, campo], valor)
            if opcion:
                leidos.setdefault(campo, [opcion])
            continue
        if _parecido(valor, texto_pegado) < PARECIDO_MINIMO:
            avisos.append(f"datos.{campo}: se descartó '{valor}' porque no está en el texto leído")
            continue
        if not any(cp.pegado(valor) == cp.pegado(v) for v in leidos.setdefault(campo, [])):
            leidos[campo].append(valor)

    datos: Dict[str, Any] = {}
    for campo, _ in tipo.campos:
        valores = leidos.get(campo)
        if not valores:
            continue
        if campo in CAMPOS_LISTA:
            datos[campo] = valores
            continue
        valor = valores[0]
        if len(valores) > 1:
            avisos.append(f"datos.{campo}: se leyeron {len(valores)} valores distintos y se conservó el primero, "
                          f"revisa que el archivo no traiga más de un documento")
        if campo in _FECHAS:
            if campo == "vigencia" and re.search(r"PERMANENTE|INDEFINID", cp.plano(valor)):
                motivos[campo] = "permanente"
                continue
            fecha = cp.leer_fecha(valor, ultima=campo == "fecha_documento")
            if fecha.iso:
                datos[campo] = fecha.iso
            elif fecha.problema == "inexistente":
                motivos[campo] = "no existe en el calendario"
                rev.mal(f"{campo}: '{valor}' no existe en el calendario")
            else:
                motivos[campo] = "ilegible"
                avisos.append(f"datos.{campo} ilegible: se leyó '{valor}'")
            continue
        corregida = (cp.corregir_curp(valor) if campo.endswith("curp")
                     else cp.corregir_rfc(valor) if campo == "rfc" else None)
        if corregida:
            avisos.append(f"datos.{campo} corregido: se leyó '{valor}' y, por las posiciones que solo admiten "
                          f"letra o número, es '{corregida}'")
            datos[campo] = corregida
            continue
        datos[campo] = valor
        if (clave, campo) not in _OPCIONES and cp.pegado(valor) not in texto_pegado \
                and not set(cp.plano(valor).split()) <= palabras_leidas:
            avisos.append(f"datos.{campo}='{valor}' no aparece literal en el texto leído")

    # "El papel no lo trae" y "no se pudo leer" son cosas distintas. Lo primero solo se
    # afirma si se ve el título, se leyó el nombre y la foto no es muy chica: donde el OCR
    # no alcanza a leer el dato, tampoco lee su etiqueta.
    nombres = [c for c in tipo.principales if c != "curp"]
    if (clave in _TITULO and _TITULO[clave].search(texto_plano) and not chica
            and all(datos.get(c) for c in nombres)):
        no_impresos = [c for c, _ in tipo.campos if c in _ETIQUETA_IMPRESA and c not in datos and c not in motivos
                       and not _ETIQUETA_IMPRESA[c].search(texto_plano)]
        for campo in no_impresos:
            motivos[campo] = "el documento no la trae impresa"
        if no_impresos:
            datos["no_impresos"] = no_impresos

    for campo in tipo.principales:
        if not datos.get(campo):
            rev.falta(f"{campo} ({motivos.get(campo, 'no se pudo leer')})")
    tipo.revisar(rev, datos, motivos)
    for antes, despues in tipo.orden:
        if motivos.get(despues) == "permanente":
            rev.bien(f"{despues} (permanente, sin fecha de vencimiento)")
        else:
            cp.revisar_orden(rev, datos, antes, despues, motivos)

    if chica:
        avisos.append(f"la foto es muy chica ({lado} px de lado largo, se recomiendan {tipo.lado_minimo} o más): "
                      f"puede haber números mal leídos, compáralos con el documento")

    return {"datos": datos, "validacion": rev.resultado(), "avisos": avisos}
