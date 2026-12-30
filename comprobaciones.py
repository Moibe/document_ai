"""Piezas compartidas por los documentos de trámite (`tramites.py`): limpiar lo que
devuelve el extractor y comprobarlo contra reglas públicas.

Aquí no hay nada de Document AI ni de un documento en particular: fechas, etiquetas
del formulario, CURP, RFC y CLABE. Todo es puro y se prueba sin red
(`python probar_tramites.py`).

Es un módulo aparte y no una ampliación de `ine.py` a propósito: INE, pasaporte y
cédula de Panamá tienen clientes en producción y no deben cambiar su respuesta. De
`ine.py` solo se importan piezas ya probadas.
"""
import re
from datetime import date
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from ine import (
    PARTICULAS_APELLIDO,
    _concuerda,
    _iniciales_clave,
    _iniciales_desde_curp,
    _sin_acentos,
    _sin_acentos_salvo_enie,
    digito_verificador_curp,
)


class Revision:
    """Acumula el resultado de las comprobaciones con la forma de `validacion`."""

    def __init__(self):
        self.coincidencias: List[str] = []
        self.discrepancias: List[str] = []
        self.sin_verificar: List[str] = []

    def bien(self, texto: str) -> None:
        self.coincidencias.append(texto)

    def mal(self, texto: str) -> None:
        self.discrepancias.append(texto)

    def falta(self, texto: str) -> None:
        self.sin_verificar.append(texto)

    def resultado(self) -> Dict[str, Any]:
        return {
            "ok": not self.discrepancias,
            "completo": not self.sin_verificar,
            "coincidencias": self.coincidencias,
            "discrepancias": self.discrepancias,
            "sin_verificar": self.sin_verificar,
        }


# --------------------------------------------------------------------------
# Texto
# --------------------------------------------------------------------------

def plano(valor: Any) -> str:
    """Mayúsculas, sin acentos ni signos, con un solo espacio: para comparar textos."""
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", _sin_acentos(str(valor or "").upper())).split())


def pegado(valor: Any) -> str:
    """Como `plano` pero sin espacios: el OCR parte los renglones donde quiere."""
    return plano(valor).replace(" ", "")


# --------------------------------------------------------------------------
# Etiquetas del formulario devueltas como si fueran el dato
# --------------------------------------------------------------------------
#
# Cuando una casilla viene vacía o borrosa, el extractor a veces devuelve lo único
# impreso cerca: la etiqueta ("PRIMER Y SEGUNDO APELLIDO" como nombre del
# progenitor). Se reconoce porque TODAS sus palabras son de formulario. Exigir una
# palabra "fuerte" evita tirar datos cortos hechos de partículas ('DE LA O' es un
# apellido real).

_FUERTES = set("""
NOMBRE NOMBRES APELLIDO APELLIDOS CURP RFC CLABE CLAVE SEXO EDAD FECHA FECHAS LUGAR HORA ENTIDAD
MUNICIPIO OFICIALIA JUZGADO LIBRO ACTA FOJA FOLIO NACIONALIDAD PARENTESCO IDENTIFICADOR REGISTRO
CERTIFICADO NACIMIENTO DEFUNCION FALLECIMIENTO FILIACION TITULAR CUENTA BANCO TIPO LICENCIA VIGENCIA
VENCIMIENTO EXPEDICION ANTIGUEDAD CEDULA CONYUGE DECLARANTE INFORMANTE CERTIFICANTE CAUSA CAUSAS
CONYUGAL OCUPACION DOMICILIO ESCOLARIDAD FIRMA PERIODO CORTE
""".split())
_DEBILES = set("""
S A O Y E DE DEL LA EL LOS LAS EN CON QUE POR AL SU UN UNA PRIMER PRIMERO SEGUNDO PATERNO MATERNO
PERSONA REGISTRADA REGISTRADO FALLECIDA FALLECIDO FINADO FINADA PADRE MADRE PADRES PROGENITOR
PROGENITORA PROGENITORES DATOS NUMERO NUM NO UNICA POBLACION ELECTRONICO CIVIL ESTADO SITUACION
COMPLETO COMPLETA CUMPLIDA CUMPLIDOS PROFESIONAL MEDICO INTERBANCARIA CLIENTE DIGITOS DONDE OCURRIO
HABITUAL DIA MES ANO ANOS DD MM AAAA DEBIDO ELECTRONICA CONDUCIR EMISION INICIO
""".split())

# Lo que se escribe para decir "aquí no va nada".
_VACIOS = {"", "NA", "SD", "NINGUNO", "NINGUNA", "NULL", "NONE", "SINDATO", "SINDATOS", "NOAPLICA"}

_ETIQUETA_NOMBRE = (r"(?:NOMBRE\s*\(?S?\)?(?:\s+COMPLETO)?|PRIMER\s+APELLIDO|SEGUNDO\s+APELLIDO|"
                    r"PRIMER\s+Y\s+SEGUNDO\s+APELLIDO|APELLIDO\s+(?:PATERNO|MATERNO)|APELLIDOS)")
_BORDE_ETIQUETA = re.compile(
    rf"^(?:{_ETIQUETA_NOMBRE}(?![A-ZÑ])[\s:,.\-]*)+|(?:[\s:,.\-]*(?<![A-ZÑ]){_ETIQUETA_NOMBRE})+$", re.IGNORECASE)


def es_etiqueta(valor: Any) -> bool:
    """¿El valor completo es texto del formulario y no un dato?"""
    palabras = plano(valor).split()
    return (any(p in _FUERTES for p in palabras)
            and all(p in _FUERTES or p in _DEBILES for p in palabras))


def es_vacio(valor: Any) -> bool:
    """Guiones, asteriscos, 'N/A'... o nada. Un número en ceros SÍ es un dato."""
    return pegado(valor) in _VACIOS


def quitar_etiqueta_de_nombre(valor: str) -> str:
    """'Nombre(s) ROBERTO' -> 'ROBERTO'. Solo para campos de nombre, donde esas
    palabras no pueden ser parte del dato."""
    return _BORDE_ETIQUETA.sub("", valor).strip()


# --------------------------------------------------------------------------
# Fechas
# --------------------------------------------------------------------------

_MESES = {"ENE": 1, "FEB": 2, "MAR": 3, "ABR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AGO": 8,
          "SEP": 9, "SET": 9, "OCT": 10, "NOV": 11, "DIC": 12,
          # Abreviaturas en inglés que usan algunos bancos y licencias
          "JAN": 1, "APR": 4, "AUG": 8, "DEC": 12}

_NUMEROS = {p: i for i, p in enumerate("""
CERO UNO DOS TRES CUATRO CINCO SEIS SIETE OCHO NUEVE DIEZ ONCE DOCE TRECE CATORCE QUINCE DIECISEIS
DIECISIETE DIECIOCHO DIECINUEVE VEINTE VEINTIUNO VEINTIDOS VEINTITRES VEINTICUATRO VEINTICINCO
VEINTISEIS VEINTISIETE VEINTIOCHO VEINTINUEVE TREINTA
""".split())}
_NUMEROS.update({"UN": 1, "PRIMERO": 1, "CUARENTA": 40, "CINCUENTA": 50, "SESENTA": 60, "SETENTA": 70,
                 "OCHENTA": 80, "NOVENTA": 90, "CIEN": 100, "CIENTO": 100, "DOSCIENTOS": 200,
                 "TRESCIENTOS": 300, "CUATROCIENTOS": 400, "QUINIENTOS": 500, "SEISCIENTOS": 600,
                 "SETECIENTOS": 700, "OCHOCIENTOS": 800, "NOVECIENTOS": 900})
_PALABRA_NUMERO = "(?:" + "|".join(sorted([*_NUMEROS, "MIL"], key=len, reverse=True)) + ")"
_RE_EN_LETRA = re.compile(rf"\b{_PALABRA_NUMERO}(?:\s+(?:Y\s+)?{_PALABRA_NUMERO})*\b")

_SEP = r"\s*[/\-. ]\s*"
_RE_FECHAS = (
    ("iso", re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")),
    ("mes", re.compile(r"(?<!\d)(\d{1,2})[\s/\-.,]*(?:(?:DE|DEL)\s+)?(" + "|".join(_MESES) +
                       r")[A-Z]*[\s/\-.,]*(?:(?:DE|DEL)\s+)?(\d{4}|\d{2})(?!\d)")),
    ("num", re.compile(rf"(?<!\d)(\d{{1,2}}){_SEP}(\d{{1,2}}){_SEP}(\d{{4}}|\d{{2}})(?!\d)")),
)


def _letra_a_numero(m: "re.Match") -> str:
    total = parcial = 0
    for palabra in m.group(0).split():
        if palabra == "MIL":
            total, parcial = total + (parcial or 1) * 1000, 0
        elif palabra != "Y":
            parcial += _NUMEROS[palabra]
    return str(total + parcial)


class Fecha(NamedTuple):
    iso: Optional[str]
    problema: Optional[str] = None  # 'ilegible' o 'inexistente' cuando no hay `iso`


def leer_fecha(valor: Any, ultima: bool = False) -> Fecha:
    """
    Lleva a ISO una fecha como la imprimen o escriben estos documentos: '30/11/2026',
    '30 / 11 / 2026', '30-NOV-2026', '30 DE NOVIEMBRE DE 2026' o con letra ('TREINTA DE
    NOVIEMBRE DE DOS MIL VEINTISÉIS'), aunque traiga más texto alrededor.

    Distingue "no se entiende" (`ilegible`) de "se lee completa pero no existe"
    (`inexistente`, '30/02/1950'): la segunda es una contradicción del documento.

    Con varias fechas en el valor toma la primera, o la última con `ultima` (el cierre
    de un periodo). Un año de dos dígitos queda ilegible: puede ser de cualquier siglo y,
    sobre todo, puede ser uno de cuatro leído a medias. Medido: un reflejo dejó
    '18/06/2024' en '18/06/20', que se habría entregado como el año 2020.
    """
    texto = _sin_acentos(str(valor or "").upper())
    texto = re.sub(r"\([^)]*\)", " ", texto)                      # '5 (CINCO) DE MARZO'
    texto = re.sub(r"(\d)\s*(?:°|º|ER\b|RO\b)", r"\1 ", texto)    # '1° DE ENERO'
    texto = re.sub(r"\b(?:DIA|MES|ANO)\b[:.]?", " ", texto)
    texto = " ".join(_RE_EN_LETRA.sub(_letra_a_numero, texto).split())

    halladas = []
    for forma, patron in _RE_FECHAS:
        for m in patron.finditer(texto):
            if not any(m.start() < fin and ini < m.end() for ini, fin, *_ in halladas):
                halladas.append((m.start(), m.end(), forma, m.groups()))
    if not halladas:
        return Fecha(None, "ilegible")

    _, _, forma, (a, b, c) = (max if ultima else min)(halladas)
    if forma == "iso":
        anio, mes, dia = a, int(b), int(c)
    else:
        dia, mes, anio = int(a), _MESES[b] if forma == "mes" else int(b), c
    if len(anio) == 2:
        return Fecha(None, "ilegible")
    try:
        return Fecha(date(int(anio), mes, dia).isoformat())
    except ValueError:
        return Fecha(None, "inexistente")


# --------------------------------------------------------------------------
# CURP
# --------------------------------------------------------------------------

# La X en la posición del sexo es la de las personas no binarias.
RE_CURP = re.compile(r"[A-Z]{4}\d{6}[HMX][A-Z]{5}[A-Z0-9]\d")


# Lo que el OCR confunde, según si en esa posición va un número o una letra.
_A_NUMERO = str.maketrans("OQDILZSGB", "000112568")
_A_LETRA = str.maketrans("01258", "OIZSB")


def corregir_curp(curp: str) -> Optional[str]:
    """
    La CURP con los caracteres que el OCR confunde puestos en su lugar ('R0O' -> 'R00'),
    o None si no hace falta o no se puede asegurar. No adivina: cada posición solo admite
    letra o número, y además el resultado tiene que cumplir el dígito verificador.

    La posición 17 admite las dos cosas (número hasta 1999, letra desde 2000) y el dígito
    no distingue ahí O de 0, así que se decide por el año: si con ese año solo pudo nacer
    en el siglo pasado, es número.
    """
    if len(curp) != 18:
        return None
    nueva = (curp[:4].translate(_A_LETRA) + curp[4:10].translate(_A_NUMERO) + curp[10]
             + curp[11:16].translate(_A_LETRA) + curp[16] + curp[17].translate(_A_NUMERO))
    if nueva[4:6].isdigit() and int(nueva[4:6]) > date.today().year % 100:
        nueva = nueva[:16] + nueva[16].translate(_A_NUMERO) + nueva[17]
    if nueva == curp or not RE_CURP.fullmatch(nueva) or str(digito_verificador_curp(nueva)) != nueva[17]:
        return None
    return nueva


def fecha_de_curp(curp: str) -> Optional[str]:
    """
    Fecha de nacimiento que codifica la CURP. El siglo lo da la posición 17: dígito
    para nacidos hasta 1999 y letra desde 2000. No se usa `ine._fecha_mrz`, que lo
    adivina por el año: a alguien nacido en 1924 lo pondría en 2024, y en un acta de
    defunción eso es lo normal.
    """
    siglo = 1900 if curp[16].isdigit() else 2000
    try:
        return date(siglo + int(curp[4:6]), int(curp[6:8]), int(curp[8:10])).isoformat()
    except ValueError:
        return None


def sexo_de_texto(valor: Any) -> Optional[str]:
    """H, M o X como los codifica la CURP. 'M' sola es ambigua (masculino o mujer): None."""
    v = plano(valor)
    if v in ("H", "HOMBRE", "MASCULINO", "MASC", "VARON"):
        return "H"
    if v in ("F", "MUJER", "FEMENINO", "FEM"):
        return "M"
    return "X" if v in ("X", "NB", "NO BINARIO") else None


def _pila(nombre: Any) -> str:
    """Nombre de pila que codifica la CURP: sin partículas y, si el primero es MARÍA o
    JOSÉ y hay otro, el segundo ('MARÍA DEL CARMEN' -> CARMEN)."""
    palabras = re.sub(r"[^A-ZÑ ]", " ", _sin_acentos_salvo_enie(nombre)).split()
    sin = [p for p in palabras if p not in PARTICULAS_APELLIDO] or palabras
    if len(sin) > 1 and sin[0] in ("MARIA", "MA", "M", "JOSE", "J"):
        return sin[1]
    return sin[0] if sin else ""


def _iniciales(paterno: Any, materno: Any, nombre: Any) -> Set[str]:
    """Las 6 letras de la CURP que salen del nombre. Donde no hay segundo apellido o
    consonante interna, la CURP pone X. Un apellido compuesto da dos formas (con y sin
    partículas) y se acepta cualquiera."""
    pila = _iniciales_clave(_pila(nombre)).ljust(2, "X")
    return {_iniciales_clave(paterno, s).ljust(2, "X") + _iniciales_clave(materno or "", s).ljust(2, "X") + pila
            for s in (False, True)}


def _repartos(completo: str) -> Iterable[Tuple[str, str, str]]:
    """Todas las formas de partir un nombre completo en (paterno, materno, nombre), con
    los nombres al principio o al final."""
    p = re.sub(r"[^A-ZÑ ]", " ", _sin_acentos_salvo_enie(completo)).split()
    for i in range(1, len(p)):
        for j in range(i + 1, len(p) + 1):
            a, b, c = " ".join(p[:i]), " ".join(p[i:j]), " ".join(p[j:])
            yield b, c, a            # NOMBRES PATERNO [MATERNO]
            yield (a, b, c) if c else (a, "", b)   # PATERNO [MATERNO] NOMBRES


def revisar_curp(rev: Revision, curp: str, etiqueta: str = "curp", *,
                 nacimiento: Any = None, sexo: Any = None,
                 partes: Optional[Tuple[Any, Any, Any]] = None, completo: Any = None) -> bool:
    """
    Formato, dígito verificador y concordancia con el nombre: por `partes` (paterno,
    materno, nombres) o por el nombre `completo`. `nacimiento` y `sexo` se comparan si
    se pasan. Devuelve si el formato es válido, para que quien llama sepa si tiene
    sentido decir que faltó comparar algo más.
    """
    if not RE_CURP.fullmatch(curp):
        rev.mal(f"{etiqueta}: '{curp}' no tiene la forma de una CURP")
        return False

    esperado = digito_verificador_curp(curp)
    if str(esperado) == curp[17]:
        rev.bien(f"{etiqueta} (dígito verificador)")
    else:
        rev.mal(f"{etiqueta}: el dígito verificador no cuadra, la CURP trae '{curp[17]}' "
                f"y el cálculo da '{esperado}'")

    codificada = fecha_de_curp(curp)
    if codificada is None:
        rev.mal(f"{etiqueta}: codifica una fecha de nacimiento que no existe ('{curp[4:10]}')")
    elif nacimiento:
        if nacimiento == codificada:
            rev.bien(f"fecha_nacimiento ({etiqueta})")
        else:
            rev.mal(f"fecha_nacimiento ({etiqueta}): el documento dice '{nacimiento}' y la CURP '{codificada}'")

    if sexo:
        letra = sexo_de_texto(sexo)
        if letra is None:
            rev.falta(f"sexo ({etiqueta}): no se puede comparar '{sexo}'")
        elif letra == curp[10]:
            rev.bien(f"sexo ({etiqueta})")
        else:
            rev.mal(f"sexo ({etiqueta}): el documento dice '{sexo}' y la CURP '{curp[10]}'")

    codigo = _iniciales_desde_curp(curp)
    if partes and partes[0] and partes[2]:
        derivadas = _iniciales(*partes)
        if not partes[1] and codigo[2] != "X":
            # La CURP dice que hay segundo apellido: no se leyó. Lo demás sí se compara.
            rev.falta(f"segundo_apellido: no se leyó y la CURP codifica uno que empieza con '{codigo[2]}'")
            codigo = codigo[:2] + "XX" + codigo[4:]
        leido = " ".join(str(x) for x in (partes[2], partes[0], partes[1]) if x)
    elif completo and len(plano(completo).split()) > 1:
        derivadas = {d for reparto in _repartos(str(completo)) for d in _iniciales(*reparto)}
        leido = completo
    else:
        return True
    if any(_concuerda(codigo, d) for d in derivadas):
        rev.bien(f"nombre ({etiqueta}, iniciales)")
    else:
        rev.mal(f"nombre ({etiqueta}): las iniciales de '{leido}' no concuerdan con las de la CURP '{curp}'")
    return True


# --------------------------------------------------------------------------
# RFC y CLABE
# --------------------------------------------------------------------------

_RE_RFC = re.compile(r"[A-ZÑ&]{3,4}(\d{6})[A-Z0-9]{2}[0-9A]")


def corregir_rfc(rfc: str) -> Optional[str]:
    """El RFC con los números que el OCR leyó como letra ('XX0' leído 'XXO') en las
    posiciones que solo admiten número: la fecha y la última, que también admite A. None
    si no hace falta o si ni así queda válido."""
    if len(rfc) not in (12, 13) or rfc_valido(rfc):
        return None
    ini = len(rfc) - 9
    nuevo = rfc[:ini] + rfc[ini:ini + 6].translate(_A_NUMERO) + rfc[-3:-1] + rfc[-1].translate(_A_NUMERO)
    return nuevo if rfc_valido(nuevo) else None


def rfc_valido(rfc: str) -> bool:
    """Forma del RFC (12 posiciones persona moral, 13 física) con una fecha posible. El
    dígito verificador no se revisa: el SAT tiene RFC vigentes que no lo cumplen."""
    m = _RE_RFC.fullmatch(rfc)
    if not m:
        return False
    aa, mm, dd = (int(m.group(1)[i:i + 2]) for i in (0, 2, 4))
    for siglo in (1900, 2000):
        try:
            date(siglo + aa, mm, dd)
            return True
        except ValueError:
            pass
    return False


def digito_control_clabe(clabe: str) -> int:
    """Dígito 18 de la CLABE: pesos 3, 7, 1 sobre los primeros 17, cada producto módulo 10."""
    return (10 - sum(int(d) * p % 10 for d, p in zip(clabe[:17], (3, 7, 1) * 6)) % 10) % 10


# Clave de institución (primeros 3 dígitos de la CLABE) y cómo puede venir impreso su
# nombre. Los nombres van como los deja `pegado`. Fuente: listado de instituciones de
# Banxico, https://www.banxico.org.mx/cep-scl/listaInstituciones.do (consultado el
# 2026-12-29; ahí la clave trae un prefijo: 40012 es 012), más nombres comerciales y
# anteriores. Lo que no está aquí no se acusa: queda en `sin_verificar`.
BANCOS: Dict[str, Tuple[str, ...]] = {
    "002": ("BANAMEX", "CITIBANAMEX", "BANCONACIONALDEMEXICO"),
    "006": ("BANCOMEXT",), "009": ("BANOBRAS",),
    "012": ("BBVA", "BANCOMER"), "014": ("SANTANDER",), "019": ("BANJERCITO",),
    "021": ("HSBC",), "030": ("BAJIO", "BANBAJIO"), "036": ("INBURSA",), "042": ("MIFEL",),
    "044": ("SCOTIABANK",), "058": ("BANREGIO",), "059": ("INVEX",), "060": ("BANSI",),
    "062": ("AFIRME",), "072": ("BANORTE", "BANCOMERCANTILDELNORTE"), "106": ("BANKOFAMERICA",),
    "108": ("MUFG",), "110": ("JPMORGAN",), "112": ("BMONEX", "MONEX"),
    "113": ("VEPORMAS", "BX"), "124": ("CITIMEXICO",), "127": ("AZTECA",),
    "128": ("KAPITAL", "AUTOFIN"), "129": ("BARCLAYS",), "130": ("COMPARTAMOS",),
    "132": ("MULTIVA",), "133": ("ACTINVER",), "135": ("NAFIN", "NACIONALFINANCIERA"),
    "136": ("INTERCAM",), "137": ("BANCOPPEL",), "138": ("UALA", "ABCCAPITAL"),
    "140": ("CONSUBANCO",), "141": ("VOLKSWAGEN",), "145": ("BBASE", "BANCOBASE"),
    "147": ("BANKAOOL",), "148": ("PAGATODO",), "150": ("INMOBILIARIOMEXICANO",),
    "151": ("FUNDACIONDONDE", "BANCODONDE"), "152": ("BANCREA",), "154": ("COVALTO", "FINTERRA"),
    "155": ("ICBC",), "156": ("SABADELL",), "157": ("SHINHAN",), "158": ("MIZUHO",),
    "159": ("BANKOFCHINA",), "160": ("BANCOS3",),
    "166": ("BABIEN", "BANCODELBIENESTAR", "BANSEFI"),
    "167": ("HEYBANCO",), "168": ("HIPOTECARIAFEDERAL",), "169": ("OPENBANK",), "170": ("REVOLUT",),
    "638": ("NUBANK", "NUMEXICO"), "646": ("STP",), "661": ("KLAR",), "670": ("LIBERTADSERVICIOS",),
    "677": ("CAJAPOPULARMEXICANA",), "688": ("CREDICLUB",), "699": ("FONDEADORA",),
    "721": ("ALBO",), "722": ("MERCADOPAGO",), "723": ("CUENCA",), "728": ("SPINBYOXXO",),
}

# Marcas de una institución que también emitieron cuentas con la clave de otra: Hey
# Banco nació dentro de Banregio y Openbank dentro de Santander.
_CLAVES_COMPARTIDAS = ({"058", "167"}, {"014", "169"})


def claves_de_banco(nombre: Any) -> Set[str]:
    """Claves que corresponden al banco impreso; vacío si no se reconoce. Los nombres
    cortos exigen ser una palabra completa, para no hallar 'BX' dentro de otra."""
    junto, palabras = pegado(nombre), plano(nombre).split()
    # Gana el nombre más largo: 'HEY BANCO, división de BANREGIO' menciona a los dos.
    return {clave for clave, alias in BANCOS.items()
            if any(a in palabras if len(a) <= 4 else a in junto for a in alias)}


def revisar_clabe(rev: Revision, clabe: str, banco: Any) -> None:
    """18 dígitos, dígito de control y clave del banco contra el banco impreso."""
    if not re.fullmatch(r"\d{18}", clabe):
        rev.mal(f"clabe: '{clabe}' no son 18 dígitos (trae {len(re.sub(r'[^0-9]', '', clabe))})")
        return
    esperado = digito_control_clabe(clabe)
    if str(esperado) == clabe[17]:
        rev.bien("clabe (dígito de control)")
    else:
        rev.mal(f"clabe: el dígito de control no cuadra, la CLABE trae '{clabe[17]}' y el cálculo da '{esperado}'")

    clave = clabe[:3]
    if not banco:
        rev.falta("clabe contra el banco impreso (no se leyó el banco)")
        return
    claves = claves_de_banco(banco)
    for grupo in _CLAVES_COMPARTIDAS:
        if claves & grupo:
            claves = claves | grupo
    if clave in claves:
        rev.bien("clabe (clave del banco)")
    elif not claves:
        rev.falta(f"clabe contra el banco impreso ('{banco}' no está en el catálogo de bancos)")
    elif clave not in BANCOS:
        rev.falta(f"clabe contra el banco impreso (la clave '{clave}' no está en el catálogo de bancos)")
    elif clave == "646" and min(claves) >= "600":
        # Varias aplicaciones de pago abrieron cuentas a través de STP antes de tener clave propia.
        rev.falta(f"clabe contra el banco impreso ('{banco}' puede operar con la clave de STP)")
    else:
        rev.mal(f"clabe: su clave de banco '{clave}' es de {BANCOS[clave][0]} y el documento dice '{banco}'")


def revisar_orden(rev: Revision, datos: Dict[str, Any], antes: str, despues: str,
                  motivos: Dict[str, str]) -> None:
    """`antes` <= `despues`. Si falta alguna, dice cuál y por qué (`motivos`)."""
    faltan = [f"{c} {motivos.get(c, 'no se pudo leer')}" for c in (antes, despues) if not datos.get(c)]
    if faltan:
        rev.falta(f"fechas ({antes} <= {despues}): {'; '.join(faltan)}")
    elif datos[antes] <= datos[despues]:  # ISO: el orden alfabético es el cronológico
        rev.bien(f"fechas ({antes} <= {despues})")
    else:
        rev.mal(f"fechas: {antes} '{datos[antes]}' es posterior a {despues} '{datos[despues]}'")
