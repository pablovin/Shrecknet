"""Format 3: editable per-record paths, normalized into the existing import contracts.

The manifest is a directory index, not a database snapshot. Every reference is to a
checksummed member, and no archive member is ever extracted to a filesystem path.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata

CATEGORIES = ("blueprints", "ledgers", "narrative", "books", "rules", "interfaces")
HEX = re.compile(r"[a-f0-9]{64}")
SEGMENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,180}")
BARE = re.compile(r"(blueprints|rules|interfaces)/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.json")


def safe_path(path):
    return (isinstance(path, str) and len(path) <= 1024 and all(SEGMENT.fullmatch(p) for p in path.split("/"))
            and path.split("/")[0] in (*CATEGORIES, "media"))


def slug(value):
    name = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:75] or "record"


def refs(value):
    """Discover canonical binary references without interpreting user text as paths."""
    if isinstance(value, dict):
        if isinstance(value.get("hash"), str) and HEX.fullmatch(value["hash"]):
            yield value["hash"], value.get("extension", "")
        if isinstance(value.get("index_asset"), str) and HEX.fullmatch(value["index_asset"]):
            yield value["index_asset"], ".json"
        for k, v in value.items():
            if k not in ("hash", "index_asset"):
                yield from refs(v)
    elif isinstance(value, list):
        for v in value:
            yield from refs(v)
    elif isinstance(value, str) and value.startswith("asset:") and HEX.fullmatch(value[6:]):
        yield value[6:], ".webp"


def encode(parts, assets, canonical):
    payload = {}
    layout = {}
    asset_paths = {}
    used = set()

    def unique(path):
        base, sep, ext = path.rpartition(".")
        if not sep or "/" in ext:
            base, ext = path, ""
        else:
            ext = "." + ext
        candidate = path
        i = 2
        while candidate in used:
            candidate = f"{base}-{i}{ext}"
            i += 1
        used.add(candidate)
        return candidate

    def put(path, value):
        path = unique(path)
        payload[path] = canonical(value)
        return path

    def records(folder, rows, key):
        return [put(f"{folder}/{slug(key(row))}.json", row) for row in rows]

    def binaries(folder, value, kind=None):
        for key, ext in refs(value):
            if key not in assets or key in asset_paths:
                continue
            ext = ext if isinstance(ext, str) and re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", ext) else ".bin"
            if kind:
                group = kind
            elif ext == ".json":
                group = "indexes"
            elif ext.lower() in (".pdf", ".docx", ".txt", ".md", ".epub", ".html"):
                group = "attachments"
            else:
                group = "images"
            path = unique(f"{folder}/{group}/{key}{ext}")
            asset_paths[key] = path
            payload[path] = assets[key]

    for category, part in parts.items():
        if category in ("blueprints", "rules"):
            key = category
            meta = {k:v for k,v in part.items() if k not in (key, "relationships")}
            entry = {"metadata": put(f"{category}/_metadata.json", meta)}
            if key in part:
                entry[key] = records(category, part[key], lambda row: row["name"])
            if "relationships" in part:
                entry["relationships"] = records("blueprints/relationships", part["relationships"],
                    lambda row: "-".join((row["source"],row["name"],row["target"])))
            layout[category] = entry
        elif category == "interfaces":
            layout[category] = records(category, part, lambda row: row["document"]["key"])
        elif category == "ledgers":
            entry = {}
            for key, rows in part.items():
                paths = []
                for i, row in enumerate(rows):
                    folder = {"objects":"entities", "events":"scenes" if row.get("kind")=="scene" else "milestones",
                              "links":"relationships", "narrative":"narrative-links", "chronology":"chronology"}[key]
                    name = slug(row.get("ref") or row.get("id") or row.get("alias") or f"{i+1}")
                    path = put(f"ledgers/{folder}/{name}.json", row)
                    binaries(f"ledgers/{folder}/{path.rsplit('/',1)[1][:-5]}", row, "gallery")
                    paths.append(path)
                entry[key] = paths
            layout[category] = entry
        else:
            entry = {"metadata":put(f"{category}/_metadata.json", {k:v for k,v in part.items() if k not in ("sources","collections")})}
            if "sources" in part:
                paths = []
                for row in part["sources"]:
                    folder = unique(f"{category}/sources/{slug(row['title'])}")
                    source = dict(row)
                    if "documents" in source:
                        docs = []
                        for doc in source["documents"]:
                            root = unique(f"{folder}/documents/{slug(doc['id'])}")
                            record = dict(doc)
                            for key in ("pages","sections","blocks"):
                                if key in record:
                                    record[key] = records(f"{root}/bookmap/{key}", record[key], lambda item: item["id"])
                            if record.get("bookmap") is not None:
                                record["bookmap"] = put(f"{root}/bookmap/map.json", record["bookmap"])
                            binaries(root, doc)
                            docs.append(put(f"{root}/document.json", record))
                        source["documents"] = docs
                    binaries(folder, row.get("file"), "original")
                    binaries(folder, row.get("cover"), "images")
                    binaries(folder, row)
                    paths.append(put(f"{folder}/source.json", source))
                entry["sources"] = paths
            if "collections" in part:
                paths = []
                for row in part["collections"]:
                    folder = unique(f"{category}/collections/{slug(row['name'])}")
                    binaries(folder, row)
                    paths.append(put(f"{folder}/collection.json", row))
                entry["collections"] = paths
            layout[category] = entry

    # An asset may be shared between independently selected records. Keep one
    # member per digest, with an explicit manifest mapping from hash to path.
    for key, raw in assets.items():
        if key not in asset_paths:
            path = f"media/attachments/{key}.bin"
            asset_paths[key] = path
            payload[path] = raw
    return payload, layout, asset_paths


def decode(manifest, files, parse):
    """Reassemble canonical category parts after checksum verification."""
    index = manifest.get("assets", {})
    if not isinstance(index, dict):
        raise ValueError("Invalid modular asset index")
    assets = {}
    for key, path in index.items():
        if not HEX.fullmatch(key) or not safe_path(path) or path not in files or not path.rsplit("/",1)[1].startswith(key + "."):
            raise ValueError("Invalid modular asset path")
        raw = files.pop(path)
        if not raw or hashlib.sha256(raw).hexdigest() != key:
            raise ValueError("Invalid modular binary digest")
        assets[key] = raw

    def take(path, prefix):
        if not safe_path(path) or not path.startswith(prefix + "/") or not path.endswith(".json") or path not in files:
            raise ValueError("Invalid or missing modular record path")
        value = parse(files.pop(path))
        if not isinstance(value, dict):
            raise ValueError("Modular record must be an object")
        return value

    def many(paths, prefix):
        if not isinstance(paths, list):
            raise ValueError("Invalid modular record list")
        return [take(p, prefix) for p in paths]

    layout = manifest.get("layout")
    if layout is None:
        # The public, hand-authored package form uses exactly the individual
        # Blueprint, rule and interface documents, with inline relationships.
        result = {}
        bp, rules, interfaces, relationships = [], [], [], []
        defaults = manifest.get("default_interfaces", [])
        if not isinstance(defaults,list) or any(not isinstance(k,str) for k in defaults):
            raise ValueError("Invalid default interface keys")
        for path in sorted(list(files)):
            if not BARE.fullmatch(path):
                raise ValueError("Unsupported hand-authored record path")
            category = path.split("/")[0]
            row = take(path, category)
            if category == "blueprints":
                for rel in row.pop("relationships", []):
                    if not isinstance(rel, dict) or ("source" in rel and rel["source"] != row["name"]):
                        raise ValueError("Invalid inline Blueprint relationship")
                    relationships.append({**rel,"source":row["name"]})
                bp.append(row)
            elif category == "rules":
                rules.append(row)
            else:
                if "document" in row:
                    interfaces.append(row)
                else:
                    # An authored interface is intended to be published in the
                    # destination, after ordinary interface validation.
                    interfaces.append({"document":row,"is_default":row["key"] in defaults,"enabled":True})
        if bp:
            result["blueprints"] = {"format":"shreckworld.ontology-blueprints","format_version":8,
                                    "name":"Content package","description":"","blueprints":bp,"relationships":relationships}
        if rules:
            result["rules"] = {"format":"shreck-rule-pack/1","source":{},"rules":rules}
        if interfaces:
            if set(defaults) - {r["document"]["key"] for r in interfaces}:
                raise ValueError("Unknown default interface key")
            result["interfaces"] = interfaces
        return result, assets

    if not isinstance(layout,dict) or not layout or set(layout)-set(CATEGORIES):
        raise ValueError("Invalid modular layout")
    result = {}
    for category, entry in layout.items():
        if category == "interfaces":
            result[category] = many(entry,category)
            continue
        if not isinstance(entry,dict):
            raise ValueError("Invalid modular category layout")
        if category == "ledgers":
            folders={"objects":"entities","links":"relationships","narrative":"narrative-links","chronology":"chronology"}
            if set(entry)-set(folders)-{"events"}:
                raise ValueError("Invalid Ledger layout")
            result[category] = {key:many(paths, "ledgers/"+folders[key] if key!="events" else "ledgers") for key,paths in entry.items()}
            continue
        part = take(entry["metadata"], category)
        if set(part)&{"blueprints","rules","relationships","sources","collections"}:
            raise ValueError("Modular metadata cannot contain inline records")
        if category in ("blueprints","rules"):
            if set(entry)-{"metadata",category,"relationships"}:
                raise ValueError("Unknown modular category layout")
            if category in entry:
                part[category] = many(entry[category],category)
            if "relationships" in entry:
                if category!="blueprints":
                    raise ValueError("Invalid rule relationships")
                part["relationships"]=many(entry["relationships"],"blueprints/relationships")
        else:
            if set(entry)-{"metadata","sources","collections"}:
                raise ValueError("Unknown source layout")
            if "collections" in entry:
                part["collections"] = many(entry["collections"],category+"/collections")
            if "sources" in entry:
                part["sources"] = []
                for path in entry["sources"]:
                    row = take(path,category+"/sources")
                    root = path.rsplit("/",1)[0]
                    if "documents" in row:
                        docs = []
                        for docpath in row["documents"]:
                            doc = take(docpath,root+"/documents")
                            dr = docpath.rsplit("/",1)[0]
                            for key in ("pages","sections","blocks"):
                                if key in doc:
                                    doc[key] = many(doc[key],dr+"/bookmap/"+key)
                            if doc.get("bookmap") is not None:
                                doc["bookmap"] = take(doc["bookmap"], dr+"/bookmap")
                            docs.append(doc)
                        row["documents"] = docs
                    part["sources"].append(row)
        result[category] = part
    if files:
        raise ValueError("Unreferenced modular archive members")
    return result, assets
