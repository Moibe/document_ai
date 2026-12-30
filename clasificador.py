"""Clasificador previo a la extracción: decide si el documento es una INE.

Existe porque el extractor NO sabe decir que no. Es un modelo de extracción:
si le das un recibo de luz, le busca CURP y domicilio de todos modos y te
devuelve algo con confianza alta. Medido en este proyecto: un PDF con una INE
y una credencial universitaria terminó devolviendo el domicilio de la
universidad con confianza 1.0000.

Un Custom Document Classifier es un procesador DISTINTO al extractor: no saca
campos, solo etiqueta el documento entero con una categoría. Se consulta antes
de extraer, y si la respuesta no es `ine` la petición se corta ahí — sin gastar
la llamada de extracción, que se cobra por página.

Referencia: `nexus_back/servicios/procesadores.py` y `servicios/esquema.py`,
donde este mismo mecanismo ya está en producción. Las decisiones no obvias de
aquí (la categoría de escape, `fromStart`, no usar `imagelessMode`) vienen de
fallos reales medidos en ese proyecto; los comentarios dicen cuáles.
"""
import asyncio
import logging
import threading
from typing import Any, Dict, Optional

import httpx
from google.auth import default
from google.auth.transport.requests import Request

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

PROJECT_ID = "62740263137"
LOCATION = "us"
PADRE = f"projects/{PROJECT_ID}/locations/{LOCATION}"

# displayName fijo: es el guardia de idempotencia. `processors.create` no acepta
# requestId y `processors.list` no filtra, así que dos ejecuciones de la
# sincronización crearían dos procesadores; buscar por este nombre exacto antes
# de crear hace que la segunda adopte el de la primera.
DISPLAY_NAME = "rad_clasificador"

# Se llena tras correr `python crear_clasificador.py`.
CLASIFICADOR_ID = "d33e91980dac1106"

# Versión fijada a propósito: sin esto Google puede promover otra versión por
# default sin aviso y cambiar el comportamiento del endpoint de un día a otro.
VERSION = "pretrained-classifier-v1.5-2025-08-05"

CATEGORIA_INE = "ine"
CATEGORIA_PASAPORTE = "pasaporte"
CATEGORIA_CEDULA_PANAMA = "cedula_panama"
CATEGORIA_OTRO = "otro"

# Categoría DERIVADA EN CÓDIGO, no del modelo. Se intentó agregarla al esquema
# del clasificador y no funciona: ante una página sin contenido Document AI no
# devuelve ninguna entidad, así que no hay dónde colgar la etiqueta — medido
# con cuatro variantes (página vacía, solo espacios, escaneo sucio con motas,
# hoja con franja del escáner) y las cuatro siguen saliendo sin entidades con
# la categoría en el esquema y sin ella. De pilón, agregarla al esquema bajó la
# confianza de una INE real de 0.9989 a 0.8950, o sea que costaba sin dar nada.
#
# La señal buena ya viene gratis en la misma respuesta: el texto que leyó el
# OCR. Medido sobre los mismos documentos: las INEs reales traen entre 468 y
# 1199 caracteres, los documentos ajenos entre 217 y 360, y las cuatro hojas en
# blanco exactamente 0.
CATEGORIA_BLANCO = "hoja_en_blanco"

# Margen amplio a propósito: lo medido son 0 caracteres contra un mínimo de 217
# en documentos con contenido, así que cualquier umbral chico separa igual de
# bien y este tolera que una mota del escáner se lea como un carácter suelto.
MAX_CARACTERES_BLANCO = 10

# Cuántas páginas ve el clasificador. No es optimización prematura: el
# procesamiento en línea topa en 15 páginas (un PDF más largo se rechaza con
# 400) y la facturación es POR PÁGINA. Para saber QUÉ es un documento basta el
# principio; el documento completo hace falta para extraerle datos, que es otra
# llamada. Riesgo aceptado: un documento que solo se distinga después de la
# página 2 se clasificaría mal.
PAGINAS_A_CLASIFICAR = 2

# Debajo de esto no se confía en la etiqueta y se deja pasar a extracción, para
# no rechazar una INE legítima por una clasificación dudosa. Rechazar de más es
# peor que extraer de más: lo segundo el bloque `validacion` todavía lo puede
# cachar, lo primero deja al usuario sin trámite.
CONFIANZA_MINIMA = 0.60


def esquema() -> Dict[str, Any]:
    """DocumentSchema del clasificador.

    Distinto al del extractor: varios entityTypes hoja, uno por categoría, cada
    uno con baseTypes ['document'] (aplica al documento ENTERO) y SIN
    properties (no extrae nada). `documentSplitter: false` le confirma a Google
    que son categorías y no cortes de partición de un archivo compuesto.

    La categoría `otro` NO es opcional. Un clasificador que solo conoce
    categorías reales no tiene dónde poner un documento desconocido y FUERZA
    todo a alguna de las que sí tiene — en nexus_back está medido dos veces:
    una captura de Figma salió clasificada como INE con 99.99% de confianza.

    Ojo con la descripción de `otro`: tiene que existir como salida, sin volverse
    más atractiva que la categoría real. En nexus_back la primera versión decía
    "...incluso si se parece un poco a alguno" y eso la convertía en la mejor
    descrita del esquema, o sea la más fácil de elegir. Se quitó al día
    siguiente. Aquí se describe de forma neutra, por eso.
    """
    return {
        "displayName": "Clasificador de documentos RAD",
        "description": "Distingue que tipo de documento de identidad es el que entra.",
        "metadata": {"documentSplitter": False},
        "entityTypes": [
            {
                "name": CATEGORIA_INE,
                "displayName": "Credencial para votar (INE/IFE)",
                "baseTypes": ["document"],
                "description": (
                    "Credencial para votar expedida por el Instituto Nacional Electoral "
                    "(INE) o el antiguo Instituto Federal Electoral (IFE) de México. "
                    "Trae la leyenda INSTITUTO NACIONAL ELECTORAL o CREDENCIAL PARA "
                    "VOTAR, la fotografía del titular, su nombre, domicilio, CURP y "
                    "clave de elector, y en el reverso una zona de lectura mecánica de "
                    "tres renglones que empieza con IDMEX. Cuenta como esta categoría "
                    "aunque el documento sea un escaneo o fotocopia, aunque traiga "
                    "sellos o firmas encima, y aunque solo venga una de las dos caras."
                ),
            },
            {
                "name": CATEGORIA_PASAPORTE,
                "displayName": "Pasaporte",
                "baseTypes": ["document"],
                "description": (
                    "Pasaporte de cualquier pais. Trae la leyenda PASAPORTE o PASSPORT, "
                    "la fotografia del titular, numero de pasaporte, nacionalidad, fechas "
                    "de expedicion y vencimiento, y al pie de la hoja de datos dos "
                    "renglones de lectura mecanica de 44 caracteres que empiezan con la "
                    "letra P."
                ),
            },
            {
                "name": CATEGORIA_CEDULA_PANAMA,
                "displayName": "Cédula de identidad de Panamá",
                "baseTypes": ["document"],
                "description": (
                    "Cédula de identidad personal de la República de Panamá, expedida por "
                    "el Tribunal Electoral. Trae la leyenda REPÚBLICA DE PANAMÁ con "
                    "TRIBUNAL ELECTORAL o DOCUMENTO DE IDENTIDAD, la fotografía del "
                    "titular, el nombre en dos renglones, un número con guiones como "
                    "8-847-1152, fecha y lugar de nacimiento, sexo, tipo de sangre y las "
                    "fechas de expedición y expiración. Cuenta como esta categoría aunque "
                    "sea una fotografía hecha con celular, una fotocopia o un escaneo."
                ),
            },
            {
                "name": CATEGORIA_OTRO,
                "displayName": "Otro documento",
                "baseTypes": ["document"],
                "description": (
                    "Documento que no es una credencial para votar ni una cédula "
                    "panameña: pasaporte, licencia de conducir, cédula profesional, comprobante de domicilio, estado "
                    "de cuenta, acta, formato bancario, o cualquier otra cosa."
                ),
            },
        ],
    }


# --------------------------------------------------------------------------
# Clasificador de los documentos de trámite (`tramites.py`)
# --------------------------------------------------------------------------
#
# Es OTRO procesador y no más categorías en el de arriba. El esquema vive en Google, no
# en el repo: agregarle categorías a `rad_clasificador` cambiaría al instante a INE,
# pasaporte y cédula de Panamá, y también en producción, que usa ese mismo procesador
# aunque el cambio solo estuviera en la rama dev. Así un acta mandada a /procesa_ine/
# sigue saliendo como `otro`, igual que siempre.
DISPLAY_NAME_TRAMITES = "rad_clasificador_tramites"
CLASIFICADOR_TRAMITES_ID = "dfd72ae8739e4a07"


def esquema_tramites() -> Dict[str, Any]:
    """DocumentSchema del clasificador de trámites.

    El acta y el certificado de defunción hablan de lo mismo y se confunden, así que cada
    descripción dice quién expide el documento, qué título lleva y qué trae que el otro
    no. INE y pasaporte van como categorías propias, y no dentro de `otro`, porque son lo
    que más se parece a una licencia y así la respuesta dice qué se mandó.
    """
    def categoria(nombre, titulo, descripcion):
        return {"name": nombre, "displayName": titulo, "baseTypes": ["document"], "description": descripcion}

    previas = {e["name"]: e for e in esquema()["entityTypes"]}
    return {
        "displayName": "Clasificador de documentos de tramite RAD",
        "description": "Distingue que documento de un tramite es el que entra.",
        "metadata": {"documentSplitter": False},
        "entityTypes": [
            categoria("acta_nacimiento", "Acta de nacimiento",
                      "Acta de nacimiento expedida por el Registro Civil de México. Lleva el título ACTA DE "
                      "NACIMIENTO y trae los datos de la persona registrada, los de sus padres y los del registro: "
                      "oficialía, libro y número de acta. Puede ser el formato nuevo, con identificador electrónico "
                      "y código QR, o uno antiguo, escrito a máquina o a mano."),
            categoria("acta_defuncion", "Acta de defunción",
                      "Acta de defunción expedida por el REGISTRO CIVIL de México. Lleva el título ACTA DE DEFUNCIÓN "
                      "y los datos del registro: oficialía o juzgado, libro, número de acta y la firma del oficial "
                      "del Registro Civil. Puede citar el número del certificado de defunción y las causas de la "
                      "muerte, pero no es el formulario médico de la Secretaría de Salud."),
            categoria("certificado_defuncion", "Certificado de defunción",
                      "Certificado de defunción de la SECRETARÍA DE SALUD de México. Lleva el título CERTIFICADO DE "
                      "DEFUNCIÓN y un folio, y es un formulario médico de preguntas numeradas con casillas, que casi "
                      "siempre se llena a mano: datos del fallecido, sitio de la defunción, causas de la defunción "
                      "con su intervalo, informante y médico certificante con su cédula profesional. No lo expide el "
                      "Registro Civil."),
            categoria("licencia", "Licencia para conducir",
                      "Licencia para conducir expedida por el gobierno de un estado de México. Es una tarjeta con "
                      "la leyenda LICENCIA PARA CONDUCIR, LICENCIA DE CONDUCIR o el tipo de conductor "
                      "(automovilista, chofer, motociclista), la fotografía del titular, el número de licencia y "
                      "las fechas de expedición y vencimiento."),
            categoria("caratula_bancaria", "Carátula bancaria o estado de cuenta",
                      "Documento de un banco sobre una cuenta de depósito: la carátula del contrato o el estado de "
                      "cuenta. Trae el nombre del banco, el del titular, el número de cuenta y la CLABE "
                      "interbancaria de 18 dígitos."),
            previas[CATEGORIA_INE],
            previas[CATEGORIA_PASAPORTE],
            categoria(CATEGORIA_OTRO, "Otro documento",
                      "Cualquier otro documento: acta de matrimonio, constancia de CURP, cédula profesional, recibo "
                      "de luz, póliza o solicitud de seguro, formato de reclamación, u otro papel."),
        ],
    }


def _token() -> str:
    credenciales, _ = default(scopes=SCOPES)
    credenciales.refresh(Request())
    return credenciales.token


_credenciales = None
_candado = threading.Lock()


def _token_guardado() -> str:
    """El mismo token mientras siga vigente (dura una hora), en vez de pedir uno por
    llamada. Medido en local: pedirlo cuesta unos 2 s."""
    global _credenciales
    with _candado:
        if _credenciales is None:
            _credenciales, _ = default(scopes=SCOPES)
        if not _credenciales.valid:
            _credenciales.refresh(Request())
        return _credenciales.token


async def token_guardado() -> str:
    """En un hilo aparte: `refresh` es bloqueante y detendría las demás peticiones."""
    return await asyncio.to_thread(_token_guardado)


def _url(api: str, ruta: str) -> str:
    return f"https://{LOCATION}-documentai.googleapis.com/{api}/{ruta}"


def cabeceras(token: Optional[str] = None) -> Dict[str, str]:
    """
    `x-goog-user-project` es necesario cuando se autentica con credenciales de
    usuario (las de `gcloud`, o sea desarrollo local): Document AI exige un
    proyecto al cual cobrar la cuota y las credenciales de usuario no lo
    traen. Con el service account del servidor es redundante pero inofensivo,
    así que va siempre y el mismo código sirve en los dos lados.
    """
    return {
        "Authorization": f"Bearer {token or _token()}",
        "Content-Type": "application/json; charset=utf-8",
        "x-goog-user-project": PROJECT_ID,
    }


async def clasificar_tramite(contenido: bytes, mime_type: str) -> Dict[str, Any]:
    """Lo mismo que `clasificar`, con las categorías de los documentos de trámite."""
    try:
        token = await token_guardado()
    except Exception as e:
        # Igual que en `clasificar`: sin clasificador se sigue, y la extracción dirá 503.
        logger.exception(f"Sin token para clasificar: {e}")
        return {"categoria": None, "confianza": None}
    return await clasificar(contenido, mime_type, CLASIFICADOR_TRAMITES_ID, token)


async def clasificar(contenido: bytes, mime_type: str,
                     procesador: str = CLASIFICADOR_ID, token: Optional[str] = None) -> Dict[str, Any]:
    """Pregunta al clasificador qué es el documento.

    Devuelve {"categoria": str|None, "confianza": float|None}. `categoria` es
    None solo si Document AI respondió sin ninguna entidad — raro teniendo la
    categoría de escape, pero se contempla en vez de asumir.

    Nunca lanza por un fallo del clasificador: si la llamada falla, devuelve
    categoría None. Un clasificador caído no debe tumbar la extracción, que es
    el servicio principal; el endpoint decide qué hacer con la duda.
    """
    import base64

    if procesador.startswith("REEMPLAZAR"):
        logger.warning("El clasificador no está configurado; se omite la clasificación.")
        return {"categoria": None, "confianza": None}

    recurso = f"{PADRE}/processors/{procesador}"
    if VERSION:
        recurso = f"{recurso}/processorVersions/{VERSION}"

    cuerpo = {
        "rawDocument": {"mimeType": mime_type, "content": base64.b64encode(contenido).decode()},
        # Solo las primeras páginas: ver PAGINAS_A_CLASIFICAR.
        # Nada de imagelessMode: una credencial se reconoce por su layout y su
        # fotografía, y ese flag es ambiguo sobre si el modelo deja de verlas
        # (en nexus_back se quitó justo investigando por qué el clasificador no
        # reconocía una INE).
        "processOptions": {"fromStart": PAGINAS_A_CLASIFICAR},
    }

    try:
        async with httpx.AsyncClient(timeout=60.0) as cliente:
            respuesta = await cliente.post(
                _url("v1", f"{recurso}:process"),
                headers=cabeceras(token),
                json=cuerpo,
            )
            respuesta.raise_for_status()
    except Exception as e:
        logger.exception(f"Falló la clasificación, se continúa sin ella: {e}")
        return {"categoria": None, "confianza": None}

    documento = respuesta.json().get("document", {})
    entidades = documento.get("entities") or []
    caracteres = len((documento.get("text") or "").strip())

    if not entidades:
        if caracteres <= MAX_CARACTERES_BLANCO:
            logger.info(f"Documento sin contenido: {caracteres} caracteres leídos.")
            return {
                "categoria": CATEGORIA_BLANCO,
                "confianza": None,
                "caracteres_leidos": caracteres,
            }
        logger.warning(
            f"El clasificador respondió sin entidades pese a leer {caracteres} caracteres."
        )
        return {"categoria": None, "confianza": None, "caracteres_leidos": caracteres}

    mejor = max(entidades, key=lambda e: e.get("confidence") or 0)
    return {
        "categoria": mejor.get("type"),
        "confianza": mejor.get("confidence"),
        "caracteres_leidos": caracteres,
    }


def es_categoria(resultado: Dict[str, Any], esperada: str) -> bool:
    """
    Si el documento debe pasar a extracción como `esperada`.

    Ante la duda se deja pasar: categoría desconocida (clasificador caído o sin
    configurar) o confianza por debajo del umbral cuentan como "sí". Se rechaza
    cuando el clasificador afirma activamente otra cosa —`otro`, o un tipo
    distinto del esperado— con confianza suficiente, y cuando el documento no
    trae contenido legible, donde no hay nada que extraer de todos modos.

    Desde que el clasificador conoce más de un tipo de documento, NO basta con
    preguntar "¿no es otro?": un pasaporte mandado a /ine se clasifica como
    `pasaporte`, que no es `otro`, y pasaría a un extractor que no le toca.
    """
    categoria = resultado.get("categoria")

    # Sin contenido legible no hay nada que extraer: rechazar es más útil que
    # devolver una respuesta vacía que el consumidor tiene que interpretar.
    if categoria == CATEGORIA_BLANCO:
        return False

    # Clasificador caído o sin veredicto: se deja pasar (ver docstring).
    if categoria is None:
        return True
    if categoria == esperada:
        return True

    confianza = resultado.get("confianza")
    return confianza is not None and confianza < CONFIANZA_MINIMA


def es_ine(resultado: Dict[str, Any]) -> bool:
    """Atajo para el endpoint de INE."""
    return es_categoria(resultado, CATEGORIA_INE)
