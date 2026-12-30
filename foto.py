"""Prepara la foto de un documento de trámite antes de mandarla a Document AI.

Llegan recortes de una foto de celular con varios papeles sobre una mesa, y eso tiene
dos problemas que se arreglan aquí:

  - Un recorte es chico: una hoja carta en una foto de 2400 px mide unos 700. El OCR
    confunde letras a ese tamaño. Medido: el mismo recorte agrandado al doble pasa de
    'NONEZ' a 'NÚÑEZ' y de 'QUNC690503MJCNXROO' a la CURP correcta.
  - El celular guarda la foto acostada y anota el giro en el EXIF. Se endereza aquí para
    no depender de que el OCR lea esa nota.

Solo lo usan los endpoints de `tramites.py`.
"""
import logging
from io import BytesIO
from typing import NamedTuple, Optional

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

LADO_OBJETIVO = 2400   # px del lado largo al que se agranda una foto chica
AUMENTO_MAXIMO = 3     # más allá solo se agranda el desenfoque
_ORIENTACION = 0x0112


class Foto(NamedTuple):
    contenido: bytes
    mime: str
    lado_original: Optional[int] = None   # px del lado largo al llegar; None en un PDF


def preparar(contenido: bytes, mime: str, tope: Optional[int] = None) -> Foto:
    """Endereza según el EXIF, agranda si es chica y reduce a `tope` si se pasa de él
    (px del lado largo; sin tope, una foto grande conserva su tamaño). Un PDF, un TIFF de varias páginas o
    una imagen que no se pueda abrir pasan tal cual: Document AI dirá si sirven."""
    if mime == "application/pdf":
        return Foto(contenido, mime)
    try:
        with Image.open(BytesIO(contenido)) as original:
            lado = max(original.size)
            escala = min(max(1, LADO_OBJETIVO / lado), AUMENTO_MAXIMO)
            if tope and lado > tope:
                escala = tope / lado
            girada = original.getexif().get(_ORIENTACION, 1) != 1
            if getattr(original, "n_frames", 1) > 1 or (escala == 1 and not girada):
                return Foto(contenido, mime, lado)
            imagen = ImageOps.exif_transpose(original)
            if imagen.mode in ("RGBA", "LA", "P"):
                # Lo transparente pasa a blanco; convertir directo lo volvería negro.
                imagen = imagen.convert("RGBA")
                fondo = Image.new("RGB", imagen.size, "white")
                fondo.paste(imagen, mask=imagen.getchannel("A"))
                imagen = fondo
            imagen = imagen.convert("RGB")
            if escala != 1:
                imagen = imagen.resize((round(imagen.width * escala), round(imagen.height * escala)),
                                       Image.Resampling.LANCZOS)
        salida = BytesIO()
        imagen.save(salida, "JPEG", quality=92)
        return Foto(salida.getvalue(), "image/jpeg", lado)
    except Exception as e:
        logger.warning(f"No se pudo preparar la imagen, se manda como llegó: {e}")
        return Foto(contenido, mime)
