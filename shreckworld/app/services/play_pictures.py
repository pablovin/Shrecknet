"""Pictures of a Play Table. They are kept here and not among the public media, because a map can be a secret."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.play_table import PlayPicture

MAX_BYTES = 30 * 1024 * 1024
MAX_PIXELS = 80_000_000
MAX_SIDE = 4096  # a battle map is looked at closely; more is slow on a phone
FORMATS = ("PNG", "JPEG", "WEBP", "GIF", "BMP")


def file_of(table_id: int, picture_id: str) -> Path:
    return get_settings().media_root / "play-tables" / str(table_id) / f"{picture_id}.webp"


def store(session: Session, table_id: int, user_id: str, name: str, contents: bytes) -> PlayPicture:
    if len(contents) > MAX_BYTES:
        raise HTTPException(413, f"A picture may have at most {MAX_BYTES // 1024 // 1024} MB")
    try:
        with Image.open(BytesIO(contents), formats=FORMATS) as source:
            if source.width * source.height > MAX_PIXELS:
                raise HTTPException(413, "The picture has too many pixels")
            # Without what the file says about its camera and its place.
            image = ImageOps.exif_transpose(source).convert("RGBA" if source.mode in ("RGBA", "P", "LA") else "RGB")
    except HTTPException:
        raise
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "This file is no picture that can be shown: use PNG, JPEG or WebP") from exc
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    picture = PlayPicture(id=str(uuid4()), table_id=table_id, user_id=user_id, name=name.strip()[:200] or "Picture",
                          width=image.width, height=image.height)
    path = file_of(table_id, picture.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="WEBP", quality=85)
    session.add(picture)
    try:
        session.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return picture
