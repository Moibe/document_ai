import asyncio
import base64
import json
import logging
import re
import httpx
import ine
import ine_atras
import cedula_panama
import clasificador
import pasaporte
import tramites
import codigos
import herramientas
from fastapi import UploadFile, HTTPException, status
from google.auth import default
from typing import Optional, Tuple, Union
from google.auth.transport.requests import Request

logger = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

# Mapeo de endpoints por tipo de documento
ENDPOINTS = {
    "pasaporte": f"https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/{pasaporte.PROCESSOR_ID}/processorVersions/{pasaporte.VERSION}:process",  # Processor "rad_pasaporte"
    "fm": "https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/edfba1d1c9ed6145:process",  # Endpoint Formas Migratorias
    "csf": "https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/339fc7810b01699b:process",  # Endpoint Sat CSF
    "cedula": "https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/2da02220d55dabf1/processorVersions/pretrained-foundation-model-v1.5-pro-2025-06-20:process",  # Endpoint Cédula Profesional
    "ine": "https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/bf35151f51b51521:process",  # Endpoint INE
    "cedula_panama": f"https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/{cedula_panama.PROCESSOR_ID}/processorVersions/{cedula_panama.VERSION}:process",  # Processor "unify_cedula_panama"
}

# Acta de nacimiento, acta y certificado de defunción, licencia y carátula bancaria
ENDPOINTS.update({
    clave: f"https://us-documentai.googleapis.com/v1/projects/62740263137/locations/us/processors/{tipo.processor_id}/processorVersions/{tramites.VERSION}:process"
    for clave, tipo in tramites.TIPOS.items()
})

# Mapeo de MIME types por tipo de documento
MIME_TYPES = {
    "fm": "image/png",             # Imagen
    "csf": "image/png",            # Imagen
    "cedula": "application/pdf",   # PDF
}

# La INE y la cédula panameña aceptan PDF e imagen: se manda a Document AI el MIME
# real del archivo.
MIME_TYPES_PERMITIDOS = ("application/pdf", "image/jpeg", "image/png", "image/tiff", "image/webp")

# Variables legadas para compatibilidad
ENDPOINT_FM = ENDPOINTS["fm"]
ENDPOINT_CSF = ENDPOINTS["csf"]
ENDPOINT_CEDULA = ENDPOINTS["cedula"]
ENDPOINT_INE = ENDPOINTS["ine"]


async def procesa_documento(
    file: Union[UploadFile, str],
    doc_type: str,
    mime_type_override: Optional[str] = None
):
    """
    Función genérica para procesar documentos con Google Document AI.
    
    Args:
        file: UploadFile (para endpoints que reciben upload) o ruta string (para archivos locales)
        doc_type: Tipo de documento ("pasaporte", "fm", "csf", "cedula")
        mime_type_override: Tipo MIME personalizado (opcional, por defecto se detecta del archivo)
    
    Returns:
        Diccionario con entidades extraídas o error
    """
    # Validar tipo de documento
    if doc_type not in ENDPOINTS:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Tipo de documento no soportado: {doc_type}. Opciones: {list(ENDPOINTS.keys())}"
        )

    endpoint_url = ENDPOINTS[doc_type]

    # Obtener credenciales y token
    try:
        credentials, _ = default(scopes=SCOPES)
        credentials.refresh(Request())
        access_token = credentials.token
        # print(f"Access token obtenido para {doc_type}")
        logger.info(f"Access token obtenido para {doc_type}")
    except Exception as e:
        # print(f"Error al obtener credenciales de Google: {e}")
        logger.exception(f"Error al obtener credenciales de Google: {e}")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No se pudieron obtener las credenciales de Google Cloud. Verifica la configuración de GOOGLE_APPLICATION_CREDENTIALS en el servidor."
        )

    #Obtengo base64 y MIME type según el tipo de entrada
    try:
        if isinstance(file, str):
            # Es una ruta de archivo local
            base64_content = herramientas.archivo_local_a_base64(file)
            mime_type = mime_type_override or MIME_TYPES.get(doc_type, "image/png")
        else:
            # Es un UploadFile
            base64_content = await herramientas.upload_a_base64(file)
            mime_type = mime_type_override or MIME_TYPES.get(doc_type, file.content_type or "application/octet-stream")
    except Exception as e:
        # print(f"Error al procesar archivo: {e}")
        logger.exception(f"Error al procesar archivo: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Error al procesar el archivo enviado: {e}"
        )

    # print(f"MIME type para {doc_type}: {mime_type}")
    logger.debug(f"MIME type para {doc_type}: {mime_type}")
    
    # Estructura del JSON para Document AI
    processor_json = {
        "rawDocument": {
            "mimeType": mime_type,
            "content": base64_content
        }
    }

    # Definir las cabeceras con el token de autenticación
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=utf-8"
    }

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(
                url=endpoint_url, 
                headers=headers, 
                json=processor_json
            )
            response.raise_for_status()

    except httpx.HTTPStatusError:
        # print(f"Error {response.status_code} del servidor Document AI.")
        # print("Mensaje de error:", response.text)
        logger.error(f"Error {response.status_code} del servidor Document AI. Mensaje: {response.text}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Error de Document AI ({response.status_code}): {response.text}"
        )

    except Exception as e:
        # print(f"Error al ejecutar Document AI: {e}")
        logger.exception(f"Error al ejecutar Document AI: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Error al comunicarse con Document AI: {e}"
        )

    # print(f"Respuesta recibida para {doc_type}")
    logger.info(f"Respuesta recibida para {doc_type}")

    try:
        data_json = response.json()
        return herramientas.obtener_datos_completos(data_json)
    except Exception as e:
        # print(f"Error al procesar respuesta: {e}")
        logger.exception(f"Error al procesar respuesta: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Error al procesar la respuesta de Document AI: {e}"
        )


# Funciones wrapper para compatibilidad con app.py (mantienen la interfaz anterior)
async def procesa_fm(image: UploadFile):
    """Procesa una forma migratoria."""
    return await procesa_documento(image, "fm")


async def procesa_csf(ruta_imagen_salida: str):
    """Procesa un archivo CSF (Constancia de Situación Fiscal)."""
    return await procesa_documento(ruta_imagen_salida, "csf", mime_type_override="image/png")


async def procesa_cedula(pdf_file: UploadFile):
    """Procesa una cédula profesional (PDF)."""
    return await procesa_documento(pdf_file, "cedula")


def _detalles_error(texto: str):
    """Saca `reason` y `metadata` del error estructurado de Document AI.

    La respuesta de error trae, además del mensaje en prosa, un bloque
    `error.details[]` con un `reason` estable y metadatos. Ejemplo real:

        {"reason": "PAGE_LIMIT_EXCEEDED",
         "metadata": {"page_limit": "15", "pages": "20"}}

    Vale mucho más que el texto: el mensaje en prosa YA CAMBIÓ una vez (en 2026
    decía "Document pages in non-imageless mode exceed the limit: 15 got 28.
    Try using imageless mode..." y hoy dice "Document pages exceed the limit:
    15 got 20"), mientras que el `reason` es parte del contrato.
    """
    try:
        error = json.loads(texto or "{}").get("error", {})
    except (ValueError, AttributeError):
        return "", {}
    for detalle in error.get("details", []):
        if detalle.get("reason"):
            return detalle["reason"], detalle.get("metadata") or {}
    return "", {}


def _desenlace_de_error(status_code: int, texto: str):
    """Traduce el error de Document AI a un desenlace accionable.

    Primero se mira el `reason` estructurado, que es estable. El texto en prosa
    queda de respaldo, buscando por SUBCADENA y no por igualdad: los mensajes
    traen números y nombres de cuota variables, y Google los reescribe. Si
    cambian de forma que ya no coincidan, el error cae en el genérico de
    siempre — se degrada, no se rompe.

    Devuelve (desenlace, mensaje) o None si no se reconoce.
    """
    reason, meta = _detalles_error(texto)
    t = (texto or "").lower()

    if reason == "PAGE_LIMIT_EXCEEDED" or ("exceed the limit" in t and "pages" in t):
        tope, trae = meta.get("page_limit"), meta.get("pages")
        if not (tope and trae):
            m = re.search(r"limit:\s*(\d+)\s*got\s*(\d+)", t)
            if m:
                tope, trae = m.group(1), m.group(2)
        if tope and trae:
            return codigos.LIMITE_PAGINAS, (
                f"El documento tiene {trae} páginas y el máximo por llamada es {tope}. "
                "Envía solo las páginas de la credencial."
            )
        return codigos.LIMITE_PAGINAS, None

    if status_code == 429 or "quota exceeded" in t or "RATE_LIMIT" in reason:
        return codigos.CUOTA_EXCEDIDA, None

    if "could not be opened or is corrupted" in t or "invalid image content" in t:
        return codigos.ARCHIVO_CORRUPTO, (
            "El archivo no se pudo abrir: está dañado, incompleto o protegido."
        )

    return None


# El processor de document_ai nombra distinto varios campos que ine.py espera con
# los nombres del esquema de santander_ia (de donde partió). Se traducen aquí, a la
# entrada, para no tener que renombrarlos dentro de ine.py.
CAMPOS_PROCESSOR_INE = {
    "estado": "estado_clave",
    "municipio": "municipio_clave",
    "localidad": "localidad_clave",
    "emision": "anio_emision",
    "fecha_registro": "anio_registro",
}


def _a_esquema_ine(entidades: dict) -> dict:
    """Renombra los campos del processor de document_ai a los que usa ine.py.

    Ojo con `domicilio`: ahí `localidad` es el municipio (ej. 'HUATABAMPO,'),
    que en el esquema de ine.py se llama `municipio_delegacion`.
    """
    traducido = {CAMPOS_PROCESSOR_INE.get(campo, campo): valor
                 for campo, valor in entidades.items()}
    domicilio = traducido.get("domicilio")
    if isinstance(domicilio, dict) and "localidad" in domicilio:
        domicilio = dict(domicilio)
        domicilio.setdefault("municipio_delegacion", domicilio.pop("localidad"))
        traducido["domicilio"] = domicilio
    return traducido


# Cómo se arma la respuesta de cada documento con el flujo nuevo (validación
# cruzada y desenlaces en `codigos`). Cada armador recibe las entidades planas.
ARMADORES = {
    "ine": lambda entidades, **kw: ine.armar_respuesta(_a_esquema_ine(entidades), **kw),
    "cedula_panama": cedula_panama.armar_respuesta,
    "pasaporte": pasaporte.armar_respuesta,
}


async def _llama_document_ai(contenido: bytes, mime_type: str, doc_type: str,
                             token_en_cache: bool = False) -> dict:
    """
    Manda el documento al processor de `doc_type` y devuelve el JSON de Document AI.

    Recibe los bytes ya leídos y no el UploadFile: el endpoint tiene que leer el
    stream antes para pasárselo también al clasificador, y solo se puede leer
    una vez. Las fallas se lanzan como `codigos.ErrorAPI`.
    """
    endpoint_url = ENDPOINTS[doc_type]

    try:
        if token_en_cache:
            access_token = await clasificador.token_guardado()
        else:
            credentials, _ = default(scopes=SCOPES)
            credentials.refresh(Request())
            access_token = credentials.token
        logger.info(f"Access token obtenido para {doc_type}")
    except Exception as e:
        logger.exception(f"Error al obtener credenciales de Google: {e}")
        raise codigos.ErrorAPI(
            codigos.SIN_CREDENCIALES,
            "No se pudieron obtener las credenciales de Google Cloud. Verifica la "
            "configuración de GOOGLE_APPLICATION_CREDENTIALS en el servidor.",
        )

    processor_json = {
        "rawDocument": {
            "mimeType": mime_type,
            "content": base64.b64encode(contenido).decode("utf-8"),
        }
    }
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json; charset=utf-8",
    }

    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url=endpoint_url, headers=headers, json=processor_json)
            response.raise_for_status()

    except httpx.HTTPStatusError:
        logger.error(f"Error {response.status_code} del servidor Document AI. Mensaje: {response.text}")
        # Varias fallas de Document AI son accionables por el usuario y no
        # merecen reportarse como "el servicio falló": documento demasiado
        # largo, cuota agotada, archivo ilegible.
        traducido = _desenlace_de_error(response.status_code, response.text)
        if traducido:
            desenlace, mensaje = traducido
            raise codigos.ErrorAPI(desenlace, mensaje)
        raise codigos.ErrorAPI(
            codigos.ERROR_DOCUMENT_AI,
            f"Error de Document AI ({response.status_code}): {response.text}",
        )

    except Exception as e:
        logger.exception(f"Error al ejecutar Document AI: {e}")
        raise codigos.ErrorAPI(
            codigos.ERROR_DOCUMENT_AI,
            f"Error al comunicarse con Document AI: {e}",
        )

    logger.info(f"Respuesta recibida para {doc_type}")

    try:
        return response.json()
    except Exception as e:
        logger.exception(f"Error al procesar respuesta: {e}")
        raise codigos.ErrorAPI(
            codigos.ERROR_DOCUMENT_AI,
            f"Error al procesar la respuesta de Document AI: {e}",
        )


def _texto(data_json: dict) -> str:
    return data_json.get("document", {}).get("text", "")


def _parece_reverso(texto: str, frente: dict) -> bool:
    """
    Si un archivo que debía ser el anverso es en realidad el reverso: trae la MRZ
    pero ninguno de los datos que solo están en el frente. Las tres condiciones
    juntas, para no rechazar un anverso mal leído: sin CURP ni clave de elector
    extraídas, sin las etiquetas que los acompañan en el texto del OCR, y con una
    MRZ localizable. Un PDF con las dos caras no cae aquí, porque su frente sí
    trae CURP.
    """
    if frente.get("curp") or frente.get("clave_elector"):
        return False
    if re.search(r"CURP|CLAVE\s+DE\s+ELECTOR", (texto or "").upper()):
        return False
    return bool(ine._mrz_en_texto(texto))


async def _procesa(contenido: bytes, mime_type: str, doc_type: str,
                   clasificacion: Optional[dict] = None,
                   atras: Optional[Tuple[bytes, str]] = None,
                   clasificacion_atras: Optional[dict] = None):
    """
    Procesa un documento (PDF o imagen) con Document AI y arma su respuesta con
    validación cruzada.

    `atras` es el reverso (bytes y tipo MIME) cuando el cliente lo manda en un
    archivo aparte: se lee en paralelo y su texto se suma al del anverso, de modo
    que la MRZ se localiza igual que cuando las dos caras vienen en un solo PDF y
    el anverso se contrasta contra ella. Con `atras` los mensajes de rechazo dicen
    cuál de los dos archivos es el problema.
    """
    prefijo_frente = "Archivo 'frente': " if atras else ""

    if atras is None:
        data_json = await _llama_document_ai(contenido, mime_type, doc_type)
        texto_frente, texto = _texto(data_json), _texto(data_json)
    else:
        data_json, data_atras = await asyncio.gather(
            _llama_document_ai(contenido, mime_type, doc_type),
            _llama_document_ai(atras[0], atras[1], doc_type),
        )
        texto_frente = _texto(data_json)
        texto_atras = _texto(data_atras)
        texto = f"{texto_frente}\n{texto_atras}"

    try:
        entidades = herramientas.obtener_datos_completos(data_json, conservar_primero=True)
        respuesta = ARMADORES[doc_type](
            entidades,
            repetidos=herramientas.contar_repetidos(data_json),
            texto_ocr=texto,
        )
    except Exception as e:
        logger.exception(f"Error al procesar respuesta: {e}")
        raise codigos.ErrorAPI(
            codigos.ERROR_DOCUMENT_AI,
            f"Error al procesar la respuesta de Document AI: {e}",
        )

    if doc_type == "ine":
        extra = {"clasificacion": clasificacion} if clasificacion else {}
        if _parece_reverso(texto_frente, respuesta["frente"]):
            raise codigos.ErrorAPI(
                codigos.ES_REVERSO_INE, prefijo_frente + codigos.ES_REVERSO_INE.mensaje, **extra)
        if atras is not None and ine_atras.armar_respuesta(texto_atras) is None:
            # El archivo con el problema es `atras`: el veredicto que se muestra es el suyo.
            extra_atras = {"clasificacion": clasificacion_atras} if clasificacion_atras else extra
            raise codigos.ErrorAPI(
                codigos.NO_ES_REVERSO_INE,
                "Archivo 'atras': " + codigos.NO_ES_REVERSO_INE.mensaje, **extra_atras)

    if clasificacion:
        respuesta["clasificacion"] = clasificacion
    if clasificacion_atras:
        respuesta["clasificacion_atras"] = clasificacion_atras
    return respuesta


async def procesa_ine(contenido: bytes, mime_type: str, clasificacion: Optional[dict] = None):
    """Procesa el anverso de una INE (PDF o imagen). Si el archivo es el reverso, responde 228."""
    return await _procesa(contenido, mime_type, "ine", clasificacion)


async def procesa_ine_ambas(frente: Tuple[bytes, str], atras: Tuple[bytes, str],
                            clasificacion: Optional[dict] = None,
                            clasificacion_atras: Optional[dict] = None):
    """
    Procesa el anverso y el reverso de una INE, mandados en archivos separados, y
    contrasta uno contra el otro. Responde 228 si el anverso es en realidad un
    reverso y 227 si el reverso no trae MRZ.
    """
    return await _procesa(frente[0], frente[1], "ine", clasificacion,
                          atras=atras, clasificacion_atras=clasificacion_atras)


async def procesa_ine_atras(contenido: bytes, mime_type: str, clasificacion: Optional[dict] = None):
    """
    Procesa solo el reverso de una INE (PDF o imagen). Responde 227 si el archivo
    no trae ninguna MRZ (lo más común: mandaron el frente).

    Se usa el processor de la INE solo para leer el texto: la MRZ no sale de
    ninguna entidad sino del OCR (ver `ine_atras`).
    """
    data_json = await _llama_document_ai(contenido, mime_type, "ine")
    try:
        respuesta = ine_atras.armar_respuesta(_texto(data_json))
    except Exception as e:
        logger.exception(f"Error al procesar respuesta: {e}")
        raise codigos.ErrorAPI(
            codigos.ERROR_DOCUMENT_AI,
            f"Error al procesar la respuesta de Document AI: {e}",
        )
    if respuesta is None:
        raise codigos.ErrorAPI(
            codigos.NO_ES_REVERSO_INE,
            **({"clasificacion": clasificacion} if clasificacion else {}))
    if clasificacion:
        respuesta["clasificacion"] = clasificacion
    return respuesta


async def procesa_pasaporte(contenido: bytes, mime_type: str, clasificacion: Optional[dict] = None):
    """Procesa un pasaporte (PDF o imagen): hoja de datos contrastada contra su MRZ TD3."""
    return await _procesa(contenido, mime_type, "pasaporte", clasificacion)


async def procesa_cedula_panama(contenido: bytes, mime_type: str, clasificacion: Optional[dict] = None):
    """Procesa una cédula de identidad panameña (PDF o imagen)."""
    return await _procesa(contenido, mime_type, "cedula_panama", clasificacion)


async def procesa_tramite(contenido: bytes, mime_type: str, clave: str,
                          clasificacion: Optional[dict] = None, lado: Optional[int] = None):
    """Procesa uno de los documentos de `tramites.TIPOS`. `lado` son los px del lado largo
    de la foto como llegó, antes de prepararla."""
    try:
        data_json = await _llama_document_ai(contenido, mime_type, clave, token_en_cache=True)
    except codigos.ErrorAPI as e:
        if e.desenlace is codigos.LIMITE_PAGINAS:
            # El mensaje de siempre habla de "la credencial".
            raise codigos.ErrorAPI(e.desenlace, e.mensaje.replace("de la credencial", "del documento"))
        raise
    try:
        respuesta = tramites.armar_respuesta(clave, data_json.get("document") or {}, lado)
    except Exception as e:
        logger.exception(f"Error al procesar respuesta: {e}")
        raise codigos.ErrorAPI(
            codigos.ERROR_DOCUMENT_AI,
            f"Error al procesar la respuesta de Document AI: {e}",
        )
    if clasificacion:
        respuesta["clasificacion"] = clasificacion
    return respuesta
