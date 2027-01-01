"""Bounded file staging for portable content. Import cannot choose any storage path."""
from pathlib import Path
import os
from io import BytesIO
from uuid import uuid4

from app.core.config import get_settings
from app.services import content_archive as archive

SOURCE_EXTENSIONS = {".pdf", ".docx", ".md", ".txt", ".html", ".htm"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def export_file(assets, path, *, root=None, extensions=None):
    if not path:
        return None
    target = Path(path).resolve()
    root = Path(root or get_settings().media_root).resolve()
    if root not in target.parents or not target.is_file() or (extensions is not None and target.suffix.lower() not in extensions):
        raise ValueError("Referenced media file is unavailable or outside its owner")
    with target.open("rb") as stream:
        raw = stream.read(archive.MAX_ASSET + 1)
    return {"hash": archive.add_asset(assets, raw), "extension": target.suffix.lower()}


def checked_asset(assets, ref, extensions):
    if not isinstance(ref, dict) or set(ref) != {"hash", "extension"} or ref["extension"] not in extensions:
        raise ValueError("Invalid file reference")
    raw = assets.get(ref["hash"])
    if raw is None:
        raise ValueError("Package is missing a referenced file")
    if ref["extension"] in IMAGE_EXTENSIONS:
        from PIL import Image, UnidentifiedImageError
        expected={".jpg":"JPEG",".jpeg":"JPEG",".png":"PNG",".webp":"WEBP",".gif":"GIF",".bmp":"BMP"}
        try:
            with Image.open(BytesIO(raw)) as im:
                if im.format != expected[ref["extension"]] or im.width*im.height > 100_000_000:
                    raise ValueError("Invalid package image dimensions or format")
                im.verify()
        except (OSError,UnidentifiedImageError,Image.DecompressionBombError) as exc:
            raise ValueError("Invalid package image") from exc
    return raw


class StagedFiles:
    """Track only newly written files. Preview and SQL failure remove them."""

    def __init__(self, assets, preview=False):
        self.assets = assets
        self.preview = preview
        self.created = []

    def store(self, ref, directory, extensions, *, filename=None):
        raw = checked_asset(self.assets, ref, extensions)
        media = get_settings().media_root.resolve()
        root = Path(directory).resolve()
        if media not in root.parents:
            raise ValueError("Invalid asset destination")
        # A caller supplies only fixed/generated names, never a package path.
        name = filename or f"{uuid4().hex}{ref['extension']}"
        if Path(name).name != name or name in (".", ".."):
            raise ValueError("Invalid generated filename")
        target = root / name
        if not self.preview:
            root.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                self.created.append(target)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        return str(target)

    def rollback(self):
        for path in reversed(self.created):
            path.unlink(missing_ok=True)
        self.created.clear()
