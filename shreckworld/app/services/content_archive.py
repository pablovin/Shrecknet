"""Portable bounded content ZIP with content-addressed, independently hashed binary media.

Archive entries are never extracted to paths chosen by the package. Format 3 stores
individual records and named binary paths; legacy formats 1 and 2 remain readable.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile

from app.services import content_modular as modular

FORMAT = "shreckworld-content/3"
BINARY_FORMAT = "shreckworld-content/2"
LEGACY_FORMAT = "shreckworld-content/1"
CATEGORIES = ("blueprints", "ledgers", "narrative", "books", "rules", "interfaces")
MAX_BYTES = 768 * 1024 * 1024
MAX_EXPANDED = 1024 * 1024 * 1024
MAX_JSON = 32 * 1024 * 1024
MAX_ASSET = 300 * 1024 * 1024
MAX_MEMBERS = 16000
ASSET_NAME = re.compile(r"assets/([a-f0-9]{64})")


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def blob_digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def add_asset(assets: dict[str, bytes], raw: bytes) -> str:
    if not raw or len(raw) > MAX_ASSET:
        raise ValueError("Invalid asset size")
    key = blob_digest(raw)
    if key not in assets:
        if sum(map(len, assets.values())) + len(raw) > MAX_EXPANDED:
            raise ValueError("Package exceeds the expanded size limit")
        assets[key] = raw
    return key


def write(parts: dict, assets: dict[str, bytes] | None = None, dependencies: dict | None = None,
          ruleset: dict | None = None) -> bytes:
    if not parts or set(parts) - set(CATEGORIES):
        raise ValueError("Unknown or empty content categories")
    for key, raw in (assets or {}).items():
        if key != blob_digest(raw) or not raw or len(raw) > MAX_ASSET:
            raise ValueError("Invalid content-addressed asset")
    payloads, layout, asset_paths = modular.encode(parts, assets or {}, canonical)
    if any(len(raw) > MAX_JSON for name, raw in payloads.items() if name not in asset_paths.values()):
        raise ValueError("Record content exceeds the JSON size limit")
    manifest = {"format": FORMAT, "files": {name: blob_digest(raw) for name, raw in payloads.items()},
                "layout": layout, "assets": asset_paths}
    if dependencies is not None:
        manifest["dependencies"] = dependencies
    if ruleset is not None:
        manifest.update(ruleset=ruleset["name"], version=ruleset["edition"])
    manifest_bytes = canonical(manifest)
    if len(manifest_bytes) > MAX_JSON or len(payloads) >= MAX_MEMBERS or sum(map(len, payloads.values())) + len(manifest_bytes) > MAX_EXPANDED:
        raise ValueError("Package content exceeds the expanded size limit")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", manifest_bytes)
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


def read_with_assets(data: bytes) -> tuple[dict, dict[str, bytes]]:
    if len(data) > MAX_BYTES:
        raise ValueError("Package exceeds the upload size limit")
    allowed = {"manifest.json", *(f"{kind}.json" for kind in CATEGORIES)}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            names = [entry.filename for entry in members]
            if (not names or len(names) > MAX_MEMBERS or len(set(names)) != len(names)
                    or "manifest.json" not in names or any(entry.flag_bits & 1 for entry in members)
                    or sum(entry.file_size for entry in members) > MAX_EXPANDED
                    or any(entry.file_size > MAX_ASSET or entry.is_dir() for entry in members)
                    or any(entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for entry in members)
                    or archive.getinfo("manifest.json").file_size > MAX_JSON):
                raise ValueError("Invalid archive members or expanded size")
            manifest = _parse(archive.read("manifest.json"))
            if not isinstance(manifest, dict) or manifest.get("format") not in (FORMAT, BINARY_FORMAT, LEGACY_FORMAT):
                raise ValueError("Unsupported package format")
            modern = manifest["format"] == FORMAT
            if modern:
                if set(manifest)-{"format","files","layout","assets","name","version","ruleset","default_interfaces","dependencies"}:
                    raise ValueError("Unsupported modular manifest field")
                if any(name!="manifest.json" and not modular.safe_path(name) for name in names):
                    raise ValueError("Invalid modular archive path")
                asset_map = manifest.get("assets", {})
                if not isinstance(asset_map,dict) or any(not isinstance(path,str) for path in asset_map.values()):
                    raise ValueError("Invalid modular asset index")
                binaries = set(asset_map.values())
            else:
                if set(manifest) != {"format","files"} or any(name not in allowed and not ASSET_NAME.fullmatch(name) for name in names):
                    raise ValueError("Invalid legacy package members")
                binaries = {name for name in names if ASSET_NAME.fullmatch(name)}
            files = manifest["files"]
            if not isinstance(files, dict) or not files or set(files) != set(names) - {"manifest.json"}:
                raise ValueError("Manifest does not match package files")
            result, assets, raw_files = {}, {}, {}
            for name, expected in files.items():
                limit = MAX_ASSET if name in binaries else MAX_JSON
                if archive.getinfo(name).file_size > limit:
                    raise ValueError("Archive member exceeds the size limit")
                with archive.open(name) as stream:
                    raw = stream.read(limit + 1)
                if len(raw) > limit or blob_digest(raw) != expected:
                    raise ValueError("Package integrity check failed")
                if modern:
                    raw_files[name] = raw
                elif name in binaries:
                    if manifest["format"] != BINARY_FORMAT or expected != ASSET_NAME.fullmatch(name).group(1) or not raw:
                        raise ValueError("Invalid binary asset reference")
                    assets[expected] = raw
                else:
                    if manifest["format"] == LEGACY_FORMAT and name not in ("blueprints.json", "rules.json", "interfaces.json"):
                        raise ValueError("Unsupported legacy category")
                    result[name[:-5]] = _parse(raw)
            if modern:
                result, assets = modular.decode(manifest, raw_files, _parse)
            if not result:
                raise ValueError("Package has no content")
            return result, assets
    except (zipfile.BadZipFile, RuntimeError, UnicodeError, OSError, NotImplementedError, RecursionError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid ZIP package") from exc


def ruleset(data: bytes) -> dict | None:
    """The ruleset that an already validated package's manifest names, with the package version as its edition."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = _parse(archive.read("manifest.json"))
    name, edition = manifest.get("ruleset"), manifest.get("version", "1")
    if name is None:
        return None
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise ValueError("Invalid ruleset name in the manifest")
    if not isinstance(edition, str) or not edition.strip() or len(edition) > 100:
        raise ValueError("Invalid package version in the manifest")
    return {"name": name.strip(), "edition": edition.strip()}


def read(data: bytes) -> dict:
    return read_with_assets(data)[0]
