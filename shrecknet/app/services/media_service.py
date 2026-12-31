from __future__ import annotations

import asyncio
import imghdr
import os
import re
import secrets
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import UploadFile
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps

from app.core.config_store import get_settings

MAX_STORED_IMAGE_WIDTH = 640
MAX_STORED_IMAGE_HEIGHT = 480
# Pictures of a character sheet are shown large and printed (`save_picture`).
MAX_PICTURE_SIZE = (1200, 1600)
# One that fills the space behind a page is wide.
MAX_BACKDROP_SIZE = (1920, 1600)
MAX_PICTURE_PIXELS = 50_000_000
PICTURE_QUALITY = 85
SCENE_GALLERY_DIRECTORY = "_scene_gallery"


class PublicMediaFiles(StaticFiles):
    """Never serve protected scene gallery bytes via the public media mount."""

    def lookup_path(self, path: str):
        if SCENE_GALLERY_DIRECTORY in Path(os.path.normpath(path)).parts:
            return "", None
        full_path, stat = super().lookup_path(path)
        if stat is not None and SCENE_GALLERY_DIRECTORY in Path(full_path).resolve().parts:
            return "", None
        return full_path, stat



class ImageValidationError(ValueError):
    pass


class PdfValidationError(ValueError):
    """Raised when a PDF upload fails validation."""


class MediaService:
    def __init__(self, *, base_path: Path | None = None) -> None:
        self.settings = get_settings()
        self.base_path = base_path or Path(self.settings.media_root)
        self.base_path.mkdir(parents=True, exist_ok=True)
        self.max_size = self.settings.max_image_upload_bytes
        self.max_width = self.settings.image_max_width
        self.max_height = self.settings.image_max_height
        self.max_pdf_bytes = self.settings.max_pdf_upload_bytes

    async def save_image(
        self,
        upload: UploadFile,
        *,
        category: str,
        identifier: str,
        resize: tuple[int, int] | None = None,
        metadata: dict[str, Any] | None = None,
        filename: str | None = None,
    ) -> str:
        contents = await self._read_limited(upload)
        image = self._prepare_image(contents, resize)

        resolved_filename = (
            self._sanitize_filename(filename)
            if filename
            else self._build_filename(upload.filename, identifier)
        )
        relative_path = Path(category) / resolved_filename
        absolute_path = self.base_path / relative_path
        absolute_path.parent.mkdir(parents=True, exist_ok=True)

        if absolute_path.exists():
            try:
                absolute_path.unlink()
            except OSError:
                # If removal fails, attempt to overwrite directly
                pass

        image_format = self._determine_format(image, contents, resolved_filename)
        image.save(absolute_path, format=image_format, optimize=True)

        return self._build_url(relative_path)

    async def save_picture(self, upload: UploadFile, *, category: str, identifier: str,
                           max_size: tuple[int, int] = MAX_PICTURE_SIZE) -> tuple[str, Path]:
        """Save a picture that is shown large, as WebP under a file name never used before.

        Returns its URL and its file, so that a caller who can't use it after all deletes it.
        """
        contents = await self._read_limited(upload)
        relative_path = Path(category) / self._build_filename("picture.webp", identifier)
        absolute_path = self.base_path / relative_path
        await asyncio.to_thread(self._write_picture, contents, absolute_path, max_size)
        return self._build_url(relative_path), absolute_path

    def _write_picture(self, contents: bytes, path: Path, max_size: tuple[int, int]) -> None:
        image = self._fit(self._decode(contents, max_pixels=MAX_PICTURE_PIXELS), *max_size)
        path.parent.mkdir(parents=True, exist_ok=True)
        image.save(path, format="WEBP", quality=PICTURE_QUALITY)

    def _decode(self, contents: bytes, *, max_pixels: int | None = None) -> Image.Image:
        self._validate_format(contents)
        try:
            with Image.open(BytesIO(contents)) as source:
                if max_pixels and source.width * source.height > max_pixels:
                    raise ImageValidationError("The image has too many pixels")
                return ImageOps.exif_transpose(source).convert(
                    "RGBA" if source.mode in ("RGBA", "P") else "RGB"
                )
        except ImageValidationError:
            raise
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
            raise ImageValidationError("The image is damaged or too large") from exc

    def _prepare_image(
        self,
        contents: bytes,
        resize: tuple[int, int] | None,
    ) -> Image.Image:
        requested_width, requested_height = resize or (self.max_width, self.max_height)
        max_width = min(requested_width, self.max_width, MAX_STORED_IMAGE_WIDTH)
        max_height = min(requested_height, self.max_height, MAX_STORED_IMAGE_HEIGHT)
        return self._fit(self._decode(contents), max_width, max_height)

    @staticmethod
    def _fit(image: Image.Image, max_width: int, max_height: int) -> Image.Image:
        """The image in its proportions within these limits; a smaller one stays as it is."""
        width, height = image.size
        if width > max_width or height > max_height:
            ratio = min(max_width / width, max_height / height)
            new_size = (max(1, int(width * ratio)), max(1, int(height * ratio)))
            image = image.resize(new_size, Image.Resampling.LANCZOS)
        return image

    async def _read_limited(self, upload: UploadFile) -> bytes:
        data = await upload.read()
        if len(data) > self.max_size:
            raise ImageValidationError("Uploaded file exceeds size limit")
        return data

    def _validate_format(self, contents: bytes) -> None:
        detected = imghdr.what(None, h=contents)
        if detected not in {"png", "jpeg", "gif", "bmp", "webp"}:
            raise ImageValidationError("Unsupported image type")

    def _guess_format(self, contents: bytes) -> str | None:
        detected = imghdr.what(None, h=contents)
        if detected is None:
            return None
        return detected.upper()

    def _build_filename(self, original_name: str | None, identifier: str) -> str:
        safe_identifier = self._sanitize_identifier(identifier)
        ext = self._extract_extension(original_name) or "png"
        token = secrets.token_urlsafe(8)
        return f"{safe_identifier}_{token}.{ext}"

    def _sanitize_identifier(self, identifier: str) -> str:
        identifier = identifier.strip().lower()
        identifier = identifier.replace("..", "")
        return re.sub(r"[^a-z0-9_-]+", "-", identifier) or "asset"

    def _sanitize_filename(self, filename: str) -> str:
        cleaned = Path(filename).name
        cleaned = cleaned.replace("..", "")
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", cleaned)
        cleaned = cleaned.strip(".-")
        if not cleaned:
            return "asset.png"
        return cleaned

    def _determine_format(
        self, image: Image.Image, contents: bytes, filename: str
    ) -> str:
        ext = Path(filename).suffix.lower().lstrip(".")
        if ext in {"jpg", "jpeg"}:
            return "JPEG"
        if ext == "png":
            return "PNG"
        if ext in {"gif", "bmp", "webp"}:
            return ext.upper()

        inferred = image.format or self._guess_format(contents) or "PNG"
        return "JPEG" if inferred.upper() == "JPG" else inferred

    def _extract_extension(self, original_name: str | None) -> str | None:
        if not original_name:
            return None
        _, ext = os.path.splitext(original_name)
        ext = ext.lower().strip(".")
        if ext in {"jpg", "jpeg", "png", "gif", "bmp", "webp"}:
            return "jpg" if ext == "jpeg" else ext
        return None

    def _build_url(self, relative_path: Path) -> str:
        relative_str = relative_path.as_posix()
        public_base = getattr(self.settings, "media_public_url", None)
        if public_base:
            public_base = public_base.rstrip("/")
            return f"{public_base}/{relative_str}"
        base_url = self.settings.media_base_url.rstrip("/")
        return f"{base_url}/{relative_str}"

    async def save_content_image(
        self,
        upload: UploadFile,
        *,
        content_type: str,
        content_id: str,
        is_main: bool = False,
        resize: tuple[int, int] | None = None,
    ) -> str:
        """
        Save an image for a specific content type and ID.

        Args:
            upload: The file to upload
            content_type: String identifying the content type (e.g., 'user', 'avatar', 'post')
            content_id: String identifying the specific content instance
            is_main: If True, saves as 'file.png' (overwrites); if False, uses incremental naming
            resize: Optional resize dimensions

        Returns:
            The URL path to the saved image
        """
        contents = await self._read_limited(upload)
        image = self._prepare_image(contents, resize)

        # Create directory path: media/content_type/content_id/
        folder_path = self.base_path / content_type / content_id
        folder_path.mkdir(parents=True, exist_ok=True)

        # Determine filename
        if is_main:
            # Main file: always 'file.png', overwrites existing
            filename = "file.png"
            file_path = folder_path / filename

            # Remove existing file if it exists
            if file_path.exists():
                try:
                    file_path.unlink()
                except OSError:
                    # If removal fails, will overwrite directly
                    pass
        else:
            # Non-main file: use incremental ID
            existing_files = list(folder_path.glob("*.png"))
            # Extract numeric IDs from existing files (excluding 'file.png')
            existing_ids = []
            for f in existing_files:
                if f.name != "file.png":
                    try:
                        file_id = int(f.stem)
                        existing_ids.append(file_id)
                    except ValueError:
                        # Skip non-numeric filenames
                        continue

            # Get next ID
            next_id = max(existing_ids, default=0) + 1
            filename = f"{next_id}.png"
            file_path = folder_path / filename

        # Save the image
        image_format = "PNG"
        image.save(file_path, format=image_format, optimize=True)

        # Build relative path for URL
        relative_path = Path(content_type) / content_id / filename
        return self._build_url(relative_path)

    async def save_content_pdf(
        self,
        upload: UploadFile,
        *,
        content_id: str,
    ) -> str:
        """
        Persist a PDF for a specific content item, preserving the original filename.

        Raises:
            PdfValidationError: If the upload does not look like a PDF or exceeds limits.
        """
        if not upload.filename:
            raise PdfValidationError("PDF file must include a filename")

        sanitized_filename = self._sanitize_pdf_filename(upload.filename)
        content_type = (upload.content_type or "").lower()
        if "pdf" not in content_type and not sanitized_filename.lower().endswith(".pdf"):
            raise PdfValidationError("Uploaded file must be a PDF")

        folder_path = self.base_path / "content" / content_id
        folder_path.mkdir(parents=True, exist_ok=True)

        file_path = folder_path / sanitized_filename
        temp_path = file_path.with_suffix(file_path.suffix + ".tmp")

        total = 0
        chunk_size = 1_048_576  # 1 MB
        first_chunk = True
        try:
            with temp_path.open("wb") as buffer:
                while True:
                    chunk = await upload.read(chunk_size)
                    if not chunk:
                        break
                    if first_chunk:
                        if not chunk.lstrip().startswith(b"%PDF"):
                            raise PdfValidationError("Uploaded file must be a valid PDF document")
                        first_chunk = False
                    total += len(chunk)
                    if total > self.max_pdf_bytes:
                        raise PdfValidationError("Uploaded PDF exceeds size limit")
                    buffer.write(chunk)

            if total == 0:
                raise PdfValidationError("Uploaded PDF file is empty")

            temp_path.replace(file_path)
        except Exception:
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)
            raise
        finally:
            await upload.seek(0)

        relative_path = Path("content") / content_id / sanitized_filename
        return self._build_url(relative_path)

    def _sanitize_pdf_filename(self, filename: str) -> str:
        cleaned = Path(filename).name
        cleaned = cleaned.replace("..", "")
        cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", cleaned)
        cleaned = cleaned.strip()
        if not cleaned:
            return "document.pdf"
        if not cleaned.lower().endswith(".pdf"):
            cleaned = cleaned.rstrip(".-")
            if not cleaned:
                cleaned = "document"
            cleaned = f"{cleaned}.pdf"
        return cleaned
