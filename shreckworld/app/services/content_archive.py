"""Portable, bounded ZIP container. Never extracts archive paths to the filesystem."""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

FORMAT = "shreckworld-content/1"
CATEGORIES = ("blueprints", "rules", "interfaces")
MAX_BYTES = 16 * 1024 * 1024
MAX_EXPANDED = 32 * 1024 * 1024


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def write(parts: dict) -> bytes:
    if not parts or set(parts) - set(CATEGORIES):
        raise ValueError("Unknown or empty content categories")
    payloads = {f"{kind}.json": canonical(value) for kind, value in parts.items()}
    manifest = {"format": FORMAT, "files": {name: hashlib.sha256(raw).hexdigest() for name, raw in payloads.items()}}
    if sum(map(len, payloads.values())) > MAX_EXPANDED:
        raise ValueError("Package content exceeds the expanded size limit")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", canonical(manifest))
        for name, raw in payloads.items():
            archive.writestr(name, raw)
    raw = output.getvalue()
    if len(raw) > MAX_BYTES:
        raise ValueError("Package exceeds the upload size limit")
    return raw


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _parse(raw):
    return json.loads(raw, object_pairs_hook=_unique_pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError("Non-finite JSON value")))


def read(data: bytes) -> dict:
    if len(data) > MAX_BYTES:
        raise ValueError("Package exceeds the upload size limit")
    allowed = {"manifest.json", *(f"{kind}.json" for kind in CATEGORIES)}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = [entry.filename for entry in members]
            if (not names or len(set(names)) != len(names) or set(names) - allowed
                    or "manifest.json" not in names or any(entry.flag_bits & 1 for entry in members)
                    or sum(entry.file_size for entry in members) > MAX_EXPANDED
                    or any(entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for entry in members)):
                raise ValueError("Invalid archive members or expanded size")
            manifest = _parse(archive.read("manifest.json"))
            if not isinstance(manifest, dict) or set(manifest) != {"format", "files"} or manifest["format"] != FORMAT:
                raise ValueError("Unsupported package format")
            files = manifest["files"]
            if not isinstance(files, dict) or not files or set(files) != set(names) - {"manifest.json"}:
                raise ValueError("Manifest does not match package files")
            result = {}
            for name, expected in files.items():
                with archive.open(name) as stream:
                    raw = stream.read(MAX_EXPANDED + 1)
                if len(raw) > MAX_EXPANDED or hashlib.sha256(raw).hexdigest() != expected:
                    raise ValueError("Package integrity check failed")
                result[name[:-5]] = _parse(raw)
            return result
    except (zipfile.BadZipFile, RuntimeError, UnicodeError, OSError, NotImplementedError, RecursionError) as exc:
        raise ValueError("Invalid ZIP package") from exc
