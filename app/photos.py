"""Car photos: resized to a sensible size and stored as JPEG files in DATA_DIR/photos."""

import re
import secrets
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from . import db

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_SIDE = 1600
NAME_RE = re.compile(r"^car-\d+-[0-9a-f]{8}\.jpg$")

Image.MAX_IMAGE_PIXELS = 60_000_000  # refuse absurdly large images


class PhotoError(ValueError):
    pass


def save_photo(car_id: int, data: bytes) -> str:
    """Store an uploaded image and return its file name."""
    if not data:
        raise PhotoError("Изберете снимка за качване.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise PhotoError("Снимката е твърде голяма (максимум 25 MB).")
    try:
        with Image.open(BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)  # respect phone rotation
            img = img.convert("RGB")
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            name = f"car-{car_id}-{secrets.token_hex(4)}.jpg"
            db.PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            img.save(db.PHOTOS_DIR / name, "JPEG", quality=85, optimize=True)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise PhotoError("Файлът не е поддържано изображение (използвайте JPG, PNG, WebP или GIF).")
    return name


def photo_path(name: str | None) -> Path | None:
    if not name or not NAME_RE.match(name):
        return None
    path = db.PHOTOS_DIR / name
    return path if path.is_file() else None


def delete_photo(name: str | None) -> None:
    path = photo_path(name)
    if path:
        path.unlink(missing_ok=True)
