"""Helpers shared by the web server and the worker."""
import io
import math
import secrets

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD = 30 * 1024 * 1024
ALLOWED = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
MIN_SHORT_SIDE = 800
# measured on the A100 with the upsampler on (pilot): seconds per image
SECONDS = {"standard": 26, "large": 33}
LARGE_AREA = 1280 * 1664


class BadUpload(Exception):
    pass


def check_image(data: bytes, what="file"):
    """Return (format, size after EXIF rotation) or raise BadUpload with a plain message."""
    if len(data) == 0:
        raise BadUpload(f"The {what} is empty.")
    if len(data) > MAX_UPLOAD:
        raise BadUpload(f"The {what} is larger than 30 MB, which is the limit. Please upload a smaller file.")
    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = im.format
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            im.load()
            size = im.size
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
        raise BadUpload(f"The {what} is not a readable image. It may be damaged or not a photo at all.") from None
    if fmt not in ALLOWED:
        raise BadUpload(f"The {what} is a {fmt} image; please upload JPG, PNG or WebP.")
    if min(size) < 64:
        raise BadUpload(f"The {what} is only {size[0]}x{size[1]} pixels; that is too small to use.")
    return fmt, size


def safe_name(prefix: str, fmt: str) -> str:
    """Our own file name; the uploaded name is never used on disk."""
    return f"{prefix}_{secrets.token_hex(8)}{ALLOWED[fmt]}"


def large_size(w: int, h: int):
    """Output size for 'large': same aspect as the mannequin, about 2.1 MP, multiples of 16."""
    s = math.sqrt(LARGE_AREA / (w * h))
    return (max(16, round(w * s / 16) * 16), max(16, round(h * s / 16) * 16))


def plain_error(e: Exception) -> str:
    name = type(e).__name__
    text = str(e)
    if "out of memory" in text.lower():
        return "The GPU ran out of memory for this image. Try the standard size, or retry when the queue is quiet."
    if isinstance(e, FileNotFoundError):
        return "A file this image needs is missing (it may have been deleted). Re-upload it and retry."
    if isinstance(e, (UnidentifiedImageError, OSError)) and "image" in text.lower():
        return "One of the input images could not be read. Re-upload it and retry."
    return f"Something went wrong while making this image ({name}: {text[:200]}). Other images continue."
