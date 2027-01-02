"""Portable Narrative Sources / Books and References adapter.

Only ontology-scoped source records and explicitly owned files are read. Templates
are copied/reused without changing globally shared hierarchy definitions. Derived
vectors are never transferred. Source, document, section and asset references are
remapped before persistence in the caller's transaction.
"""
from __future__ import annotations

from pathlib import Path
import json
import math
from datetime import datetime, timezone
from uuid import uuid4
from urllib.parse import urlsplit, unquote

from sqlalchemy import select, text
from app.core.config import get_settings
from app.models.sources import SourceHierarchy, SourceOrganization, SourceAsset
from app.models.source_collection import SourceCollection
from app.models.shreckworld import ShreckWorldLibraryItem as Item, ShreckWorldDocumentChunk as Chunk
from app.models.document import (
    ShreckWorldDocument as Document, ShreckWorldDocumentPage as Page,
    ShreckWorldDocumentSection as Section, ShreckWorldDocumentBlock as Block,
    ShreckWorldDocumentBookMap as BookMap,
)
from app.schemas.sources import HierarchyInput, OrganizationInput
from app.repositories.source_scope import OntologyScope
from app.schemas.source_collections import CollectionUpdate
from app.services import source_workspace, source_assets, source_collections, content_archive as archive
from app.services.content_media import export_file, SOURCE_EXTENSIONS, IMAGE_EXTENSIONS, checked_asset

TYPES = {"narrative": "narrative", "books": "explanatory"}
ITEM_FIELDS = ("title", "authors", "description", "authored", "authority_tier", "authority_priority", "original_filename", "mime_type")
TEMPLATE_FIELDS = ("source_type", "name", "description", "section_types", "archived")
DOCUMENT_FIELDS = ("is_active", "source_sha256", "parser_name", "parser_version", "embedding_version", "embedding_model",
                   "embedding_fingerprint", "embedding_dimension")
PAGE_FIELDS = ("page_number", "page_label", "width", "height")
SECTION_FIELDS = ("parent_section_id", "heading", "heading_level", "heading_path")
BLOCK_FIELDS = ("section_id", "block_type", "display_text", "reading_order", "docling_reference", "provenance", "block_metadata")
CHUNK_FIELDS = ("page_number", "ordinal", "text", "embedding_json", "chunk_role", "parent_chunk_id", "section_id",
                "content_type", "embedding_text", "heading_path", "source_block_ids", "page_numbers", "token_count", "context_reduced")


def _fields(row, names):
    return {name: getattr(row, name) for name in names}


def _id():
    return str(uuid4())


def _records(session, world, category):
    source_type = TYPES[category]
    items = list(session.scalars(select(Item).where(Item.ontology_id == world, Item.source_type == source_type)))
    collections = list(session.scalars(select(SourceCollection).where(SourceCollection.ontology_id == world,
                                                                      SourceCollection.source_type == source_type)))
    return items, collections


def _key(kind, row):
    return f"{kind}:{row.id}"


def catalog(session, world, category):
    items, collections = _records(session, world, category)
    return [{"id": _key("source", r), "label": r.title} for r in items] + [
        {"id": _key("collection", r), "label": r.name + " (hierarchy)"} for r in collections]


def _template(session, row, assets):
    template = session.get(SourceHierarchy, (row.hierarchy_template_id, row.hierarchy_template_version))
    if template is None:
        raise ValueError("Source hierarchy template is missing")
    return {"id": template.id, "version": template.version, **_fields(template, TEMPLATE_FIELDS),
            "image": export_file(assets, template.image_path, extensions=IMAGE_EXTENSIONS)}


def _doc_export(session, doc, assets):
    result = {"id": doc.id, **_fields(doc, DOCUMENT_FIELDS)}
    for kind, model, fields in (("pages", Page, PAGE_FIELDS), ("sections", Section, SECTION_FIELDS), ("blocks", Block, BLOCK_FIELDS)):
        result[kind] = [{"id": r.id, **_fields(r, fields)}
                        for r in session.scalars(select(model).where(model.document_id == doc.id))]
    bookmap = session.get(BookMap, doc.id)
    result["bookmap"] = {"map_version": bookmap.map_version, "payload": bookmap.payload} if bookmap else None
    chunks = [{"id":r.id, **_fields(r, CHUNK_FIELDS)}
              for r in session.scalars(select(Chunk).where(Chunk.document_id==doc.id).order_by(Chunk.ordinal, Chunk.id))]
    result["index_asset"] = archive.add_asset(assets, archive.canonical(chunks)) if chunks else None
    return result


def _item_export(session, item, assets):
    organization = source_workspace.get_organization(session, item)
    if organization.unresolved_section_ids:
        raise ValueError(f"{item.title}: unresolved section references")
    nodes = [node.model_dump(mode="json") for node in organization.nodes]
    attached = {asset for node in organization.nodes for asset in
                (node.metadata.image_asset_id, node.metadata.markdown_asset_id) if asset}
    section_assets = []
    for identifier in sorted(attached):
        row = source_assets.read_asset(session, item.id, identifier)
        section_assets.append({"id": row.id, "section_id": row.section_id, "kind": row.kind, "mime_type": row.mime_type,
                               "file": export_file(assets, row.storage_path, extensions={".md", *IMAGE_EXTENSIONS})})
    # Resolve legacy Shrecknet media only from the configured, read-only media
    # mount. External images stay references; no URL is fetched.
    for node in nodes:
        metadata=node["metadata"]
        legacy=metadata.get("legacy_image_url")
        if not legacy or metadata.get("image_asset_id"):
            metadata["legacy_image_url"]=None
            continue
        address=urlsplit(legacy)
        path=unquote(address.path)
        candidate=None
        root=getattr(get_settings(),"legacy_media_root",None)
        if root and "/media/" in path:
            relative=path.split("/media/",1)[1]
            candidate=(Path(root)/relative).resolve()
            if Path(root).resolve() not in candidate.parents or not candidate.is_file():
                candidate=None
        if candidate:
            identifier=source_assets.asset_id(item.id,node["id"],"image")
            ref=export_file(assets,candidate,root=root,extensions=IMAGE_EXTENSIONS)
            mime={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp",".gif":"image/gif",".bmp":"image/bmp"}[ref["extension"]]
            section_assets.append({"id":identifier,"section_id":node["id"],"kind":"image","mime_type":mime,"file":ref})
            metadata["image_asset_id"]=identifier
            metadata["legacy_image_url"]=None
        elif address.scheme not in ("http","https") or not address.netloc or address.username or address.password:
            raise ValueError(f"{item.title}: unavailable legacy image")
    docs = list(session.scalars(select(Document).where(Document.library_item_id == item.id)))
    return {"id": item.id, **_fields(item, ITEM_FIELDS), "revision": item.source_revision,
            "source_hash": item.source_sha256, "template": _template(session, item, assets),
            "file": export_file(assets, item.storage_path or item.pdf_path, extensions=SOURCE_EXTENSIONS),
            "cover": export_file(assets, item.cover_path, extensions=IMAGE_EXTENSIONS),
            "nodes": nodes, "assets": section_assets, "documents": [_doc_export(session, r, assets) for r in docs]}


def _collection_export(session, collection, assets):
    nodes = []
    for node in collection.nodes or []:
        entry = dict(node)
        entry.pop("graph_source_entity_ids", None)
        entry["artwork"] = (export_file(assets, source_collections.entry_image(session,
            OntologyScope(collection.ontology_id, ""), collection.id, entry["id"]),
            extensions=IMAGE_EXTENSIONS) if entry.get("image_key") else None)
        entry["image_key"] = None
        nodes.append(entry)
    return {"id": collection.id, "name": collection.name, "description": collection.description,
            "revision": collection.revision, "archived": collection.archived,
            "template": _template(session, collection, assets), "nodes": nodes}


def export(session, world, category, keys, assets):
    items, collections = _records(session, world, category)
    items_by_id = {r.id: r for r in items}
    collection_by_id = {r.id: r for r in collections}
    known = {_key("source", r) for r in items} | {_key("collection", r) for r in collections}
    if set(keys) - known:
        raise ValueError("Unknown selected source or collection")
    source_ids = {k[7:] for k in keys if k.startswith("source:")}
    collection_ids = {k[11:] for k in keys if k.startswith("collection:")}
    # A chosen collection requires its attached documents. A chosen source
    # retains its containing collection and hence its full hierarchy context.
    changed = True
    while changed:
        before = (len(source_ids), len(collection_ids))
        for row in collections:
            attached = {sid for node in row.nodes or [] for sid in node.get("source_ids", [])}
            if row.id in collection_ids or attached & source_ids:
                collection_ids.add(row.id)
                source_ids.update(attached)
        changed = before != (len(source_ids), len(collection_ids))
    if source_ids - items_by_id.keys():
        raise ValueError("A hierarchy references a missing or foreign source")
    return {"sources": [_item_export(session, items_by_id[i], assets) for i in sorted(source_ids)],
            "collections": [_collection_export(session, collection_by_id[i], assets) for i in sorted(collection_ids)]}


def inventory(part):
    return [{"id": "source:" + r["id"], "label": r["title"]} for r in part.get("sources", [])] + [
        {"id": "collection:" + r["id"], "label": r["name"] + " (hierarchy)"} for r in part.get("collections", [])]


def select_part(part, keys):
    if set(keys) - {r["id"] for r in inventory(part)}:
        raise ValueError("Unknown selected source")
    source_ids = {k[7:] for k in keys if k.startswith("source:")}
    collection_ids = {k[11:] for k in keys if k.startswith("collection:")}
    changed = True
    while changed:
        before = (len(source_ids), len(collection_ids))
        for row in part["collections"]:
            attached = {sid for node in row["nodes"] for sid in node["source_ids"]}
            if row["id"] in collection_ids or attached & source_ids:
                source_ids.update(attached)
                collection_ids.add(row["id"])
        changed = before != (len(source_ids), len(collection_ids))
    if source_ids - {r["id"] for r in part["sources"]}:
        raise ValueError("Collection source missing from package")
    return {"sources": [r for r in part["sources"] if r["id"] in source_ids],
            "collections": [r for r in part["collections"] if r["id"] in collection_ids]}


def _remap(value, mapping):
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_remap(v, mapping) for v in value]
    if isinstance(value, dict):
        return {mapping.get(key, key): _remap(v, mapping) for key, v in value.items()}
    return value


def _strict_fields(raw, allowed):
    if not isinstance(raw, dict) or set(raw) - set(allowed):
        raise ValueError("Unexpected portable source fields")


def _chunks(doc, assets):
    key = doc.get("index_asset")
    if not key:
        return []
    if key not in assets:
        raise ValueError("Missing document indexing data")
    chunks = archive._parse(assets[key])
    if not isinstance(chunks, list) or len(chunks) > 200000:
        raise ValueError("Invalid document chunk collection")
    ids = {chunk["id"] for chunk in chunks}
    if len(ids) != len(chunks):
        raise ValueError("Duplicate chunk IDs")
    blocks = {r["id"] for r in doc["blocks"]}
    sections = {r["id"] for r in doc["sections"]}
    dim = doc["embedding_dimension"]
    if not isinstance(dim, int) or dim < 1 or dim > 16384:
        raise ValueError("Invalid embedding dimension")
    for chunk in chunks:
        _strict_fields(chunk, ("id", *CHUNK_FIELDS))
        vector = archive._parse(chunk["embedding_json"])
        if chunk["chunk_role"] not in ("child", "parent") or not isinstance(vector, list):
            raise ValueError("Invalid document chunk")
        if chunk["chunk_role"] == "child" and (len(vector) != dim or not all(type(v) in (float,int) and math.isfinite(v) for v in vector)):
            raise ValueError("Invalid semantic vector")
        if chunk["chunk_role"] == "parent" and vector:
            raise ValueError("Parent chunk cannot contain a semantic vector")
        if chunk["parent_chunk_id"] and chunk["parent_chunk_id"] not in ids:
            raise ValueError("Missing parent chunk")
        if chunk["section_id"] and chunk["section_id"] not in sections:
            raise ValueError("Missing indexed section")
        if set(chunk["source_block_ids"] or []) - blocks:
            raise ValueError("Missing indexed block")
    return chunks


def validate(part, category, assets):
    """Validate all portable references before choosing what to import."""
    _strict_fields(part, ("sources", "collections"))
    ids = set()
    for item in part["sources"]:
        _strict_fields(item, ("id", *ITEM_FIELDS, "revision", "source_hash", "template", "file", "cover", "nodes", "assets", "documents"))
        if item["id"] in ids:
            raise ValueError("Duplicate source ID")
        filename=item.get("original_filename")
        if filename and (Path(filename).name!=filename or any(c in filename for c in ("\r","\n","\x00"))):
            raise ValueError("Invalid portable source filename")
        ids.add(item["id"])
        _validate_template(item["template"], category, assets)
        raw = checked_asset(assets, item["file"], SOURCE_EXTENSIONS)
        if archive.blob_digest(raw) != item["source_hash"]:
            raise ValueError("Source hash mismatch")
        if item["cover"]:
            checked_asset(assets, item["cover"], IMAGE_EXTENSIONS)
        org = OrganizationInput(expected_revision=1, nodes=item["nodes"])
        if next(n.id for n in org.nodes if n.parent_id is None) != "source-" + item["id"]:
            raise ValueError("Invalid source root")
        docs = {}
        for doc in item["documents"]:
            _strict_fields(doc, ("id", *DOCUMENT_FIELDS, "pages", "sections", "blocks", "bookmap", "index_asset"))
            if doc["id"] in docs:
                raise ValueError("Duplicate source document")
            docs[doc["id"]] = doc
            document_ids = {doc["id"]}
            for key, fields in (("pages", PAGE_FIELDS), ("sections", SECTION_FIELDS), ("blocks", BLOCK_FIELDS)):
                for entry in doc[key]:
                    _strict_fields(entry, ("id", *fields))
                    if entry["id"] in document_ids:
                        raise ValueError("Duplicate structured document ID")
                    document_ids.add(entry["id"])
            section_ids = {r["id"] for r in doc["sections"]}
            if any(r["parent_section_id"] is not None and r["parent_section_id"] not in section_ids for r in doc["sections"]):
                raise ValueError("Missing document parent section")
            if any(r["section_id"] not in section_ids for r in doc["blocks"]):
                raise ValueError("Missing document block section")
            if doc["bookmap"]:
                from app.services.book_map_contract import read_book_map
                _strict_fields(doc["bookmap"], ("map_version", "payload"))
                read_book_map(doc["bookmap"]["payload"])
            _chunks(doc, assets)
        node_ids = {node.id for node in org.nodes}
        asset_ids = {}
        for asset in item["assets"]:
            _strict_fields(asset, ("id", "section_id", "kind", "mime_type", "file"))
            if asset["id"] in asset_ids or asset["section_id"] not in node_ids or asset["kind"] not in ("markdown", "image"):
                raise ValueError("Invalid source section asset")
            asset_ids[asset["id"]] = (asset["section_id"], asset["kind"])
            checked_asset(assets, asset["file"], {".md"} if asset["kind"] == "markdown" else IMAGE_EXTENSIONS)
            expected={".png":"image/png",".jpg":"image/jpeg",".jpeg":"image/jpeg",".webp":"image/webp",".gif":"image/gif",".bmp":"image/bmp"}
            if asset["kind"]=="image" and asset["mime_type"]!=expected.get(asset["file"]["extension"]):
                raise ValueError("Invalid section image MIME type")
            if asset["kind"]=="markdown" and asset["mime_type"] not in ("text/markdown","text/plain","text/markdown; charset=utf-8"):
                raise ValueError("Invalid Markdown MIME type")
        for node in org.nodes:
            if node.content_reference.kind == "extracted":
                doc = docs.get(node.content_reference.document_id)
                if doc is None or doc["source_sha256"] != node.content_reference.source_sha256 or not doc["bookmap"]:
                    raise ValueError("Missing extracted document reference")
            for kind, identifier in (("image", node.metadata.image_asset_id), ("markdown", node.metadata.markdown_asset_id)):
                if identifier and asset_ids.get(identifier) != (node.id, kind):
                    raise ValueError("Missing source section media")
            if node.metadata.legacy_image_url:
                address=urlsplit(node.metadata.legacy_image_url)
                if address.scheme not in ("http","https") or not address.netloc or address.username or address.password:
                    raise ValueError("Invalid external image reference")
    collections = set()
    for row in part["collections"]:
        _strict_fields(row, ("id", "name", "description", "revision", "archived", "template", "nodes"))
        if row["id"] in collections:
            raise ValueError("Duplicate collection")
        collections.add(row["id"])
        _validate_template(row["template"], category, assets)
        nodes = []
        for entry in row["nodes"]:
            portable = dict(entry)
            image = portable.pop("artwork", None)
            if image:
                checked_asset(assets, image, {".png", ".jpg", ".webp"})
            if set(portable["source_ids"]) - ids:
                raise ValueError("Collection references a missing source")
            if portable.get("image_key") or portable.get("graph_source_entity_ids"):
                raise ValueError("Invalid portable collection entry")
            nodes.append(portable)
        CollectionUpdate(expected_revision=1, name=row["name"], description=row["description"], archived=row["archived"], nodes=nodes)


def _validate_template(template, category, assets):
    _strict_fields(template, ("id", "version", *TEMPLATE_FIELDS, "image"))
    model = HierarchyInput(**{k: template[k] for k in TEMPLATE_FIELDS})
    if model.source_type != TYPES[category]:
        raise ValueError("Incorrect hierarchy category")
    if template["image"]:
        checked_asset(assets, template["image"], IMAGE_EXTENSIONS)


def _import_template(session, template, files, mappings):
    key = (template["id"], template["version"])
    if key in mappings:
        return mappings[key]
    current = session.get(SourceHierarchy, key)
    # Reuse only when definition and artwork match. Do not edit global templates.
    image_hash = template["image"]["hash"] if template["image"] else None
    existing_hash = None
    if current and current.image_path:
        try:
            path = Path(current.image_path).resolve()
            if get_settings().media_root.resolve() not in path.parents:
                raise ValueError("Invalid hierarchy artwork")
            existing_hash = archive.blob_digest(path.read_bytes())
        except OSError:
            existing_hash = "missing"
    if current and _fields(current, TEMPLATE_FIELDS) == {k: template[k] for k in TEMPLATE_FIELDS} and existing_hash == image_hash:
        chosen = current.id, current.version
    else:
        ident = _id()
        path = files.store(template["image"], get_settings().media_root / "hierarchies" / ident, IMAGE_EXTENSIONS) if template["image"] else None
        session.add(SourceHierarchy(id=ident, version=1, image_path=path, **{k: template[k] for k in TEMPLATE_FIELDS}))
        session.flush()
        chosen = ident, 1
    mappings[key] = chosen
    return chosen


def _import_document(session, item, raw, mapping, files):
    ident = mapping[raw["id"]]
    root = get_settings().media_root / "ontologies" / str(item.ontology_id) / item.id / "parsed" / ident
    chunks = _chunks(raw, files.assets)
    fields = {k: raw[k] for k in DOCUMENT_FIELDS}
    if not chunks:
        fields.update(embedding_version="portable-unindexed", embedding_model="portable-unindexed",
                      embedding_fingerprint="0" * 64, embedding_dimension=1)
    # SQL generation remains the authoritative source of embeddings and citation metadata.
    doc = Document(id=ident, library_item_id=item.id, manifest_path=str(root / "ingestion_manifest.json"), **fields)
    session.add(doc)
    session.flush()
    for key, model, fields in (("pages", Page, PAGE_FIELDS), ("sections", Section, SECTION_FIELDS), ("blocks", Block, BLOCK_FIELDS)):
        for entry in raw[key]:
            session.add(model(id=mapping[entry["id"]], document_id=ident,
                              **_remap({k: entry[k] for k in fields}, mapping)))
    if raw["bookmap"]:
        session.add(BookMap(document_id=ident, map_version=raw["bookmap"]["map_version"],
                            payload=_remap(raw["bookmap"]["payload"], mapping)))
    for chunk in chunks:
        session.add(Chunk(id=mapping[chunk["id"]], library_item_id=item.id, document_id=ident,
                          **_remap({k:chunk[k] for k in CHUNK_FIELDS}, mapping)))
    if doc.is_active and chunks and session.bind.dialect.name == "sqlite":
        records = [{"chunk_id": mapping[r["id"]], "document_id":ident, "title":item.title,
                    "heading_path":" > ".join(r["heading_path"] or []), "text":r["text"]}
                   for r in chunks if r["chunk_role"]=="child"]
        if records:
            session.execute(text("INSERT INTO shreckworld_chunk_fts(chunk_id,document_id,title,heading_path,text) VALUES (:chunk_id,:document_id,:title,:heading_path,:text)"),records)
    if not files.preview:
        manifest = {"ingestion_id":ident,"source_sha256":doc.source_sha256,"status":"completed",
                    "embedding_version":doc.embedding_version,"book_map_version":raw["bookmap"]["map_version"] if raw["bookmap"] else None,
                    "portable_import":True}
        root.mkdir(parents=True,exist_ok=True)
        path=root/"ingestion_manifest.json"
        with path.open("x", encoding="utf-8") as stream:
            files.created.append(path)
            json.dump(manifest,stream)
    return doc


def _candidate(rows, raw, name):
    by_id = [r for r in rows if str(r.id) == raw["id"]]
    if by_id:
        return by_id[0]
    matches = [r for r in rows if getattr(r, name).casefold() == raw[name].casefold()]
    if len(matches) > 1:
        raise ValueError("Ambiguous duplicate; rename the destination record before import")
    return matches[0] if matches else None


def _merge_source(session, item, raw, files, mapping):
    """Merge a matching source binary without losing the destination organization/index."""
    from app.services.content_conflicts import merge
    from copy import deepcopy
    mapping[raw["id"]] = item.id
    root_id = "source-" + item.id
    mapping["source-" + raw["id"]] = root_id
    original = [n.model_dump(mode="json") for n in source_workspace.get_organization(session,item).nodes]
    nodes = {n["id"]:n for n in original}
    occupied = {(n["parent_id"],n["order"]) for n in original}
    template = session.get(SourceHierarchy,(item.hierarchy_template_id,item.hierarchy_template_version))
    if not template or any(n["section_type"] not in [*template.section_types,"Source"] for n in raw["nodes"]):
        raise ValueError("Source hierarchy differs; use incoming or keep both")
    active = session.scalar(select(Document).where(Document.library_item_id==item.id,Document.is_active.is_(True)))
    imported_indexes=[]
    for document in raw["documents"]:
        # Keep the existing active index. Additional historic generations are
        # retained for any incoming extracted-section references.
        copy=deepcopy(document)
        if active:
            copy["is_active"]=False
        mapping[copy["id"]]=_id()
        for group in ("pages","sections","blocks"):
            for entry in copy[group]:
                mapping[entry["id"]]=_id()
        for chunk in _chunks(copy,files.assets):
            mapping[chunk["id"]]=_id()
        imported=_import_document(session,item,copy,mapping,files)
        if imported.is_active and copy.get("index_asset"):
            imported_indexes.append(imported.id)
            active=imported
    for incoming in raw["nodes"]:
        if incoming["parent_id"] is not None:
            mapping[incoming["id"]]=incoming["id"]
    root=get_settings().media_root / "ontologies" / str(item.ontology_id) / item.id
    for asset in raw["assets"]:
        section_id=mapping[asset["section_id"]]
        field="image_asset_id" if asset["kind"]=="image" else "markdown_asset_id"
        prior=nodes.get(section_id,{}).get("metadata",{}).get(field)
        if prior:
            mapping[asset["id"]]=prior
            continue
        asset_id=source_assets.asset_id(item.id,section_id,asset["kind"])
        mapping[asset["id"]]=asset_id
        existing=session.get(SourceAsset,asset_id)
        if existing:
            continue
        path=files.store(asset["file"],root/"assets"/asset_id,{".md",*IMAGE_EXTENSIONS})
        session.add(SourceAsset(id=asset_id,source_id=item.id,section_id=section_id,kind=asset["kind"],
                               storage_path=path,mime_type=asset["mime_type"],content_sha256=asset["file"]["hash"]))
    for raw_node in raw["nodes"]:
        node=_remap(raw_node,mapping)
        old=nodes.get(node["id"])
        if old:
            # Keep conflicting section identity/order and extracted content;
            # add only missing metadata and authored paragraphs.
            old["metadata"]=merge(old["metadata"],node["metadata"])
            if old["content_reference"]["kind"]==node["content_reference"]["kind"]=="authored":
                old["content_reference"]=merge(old["content_reference"],node["content_reference"])
            continue
        while (node["parent_id"],node["order"]) in occupied:
            node["order"]+=1
        occupied.add((node["parent_id"],node["order"]))
        nodes[node["id"]]=node
    merged=OrganizationInput(expected_revision=item.source_revision,nodes=list(nodes.values()))
    item.source_revision+=1
    session.add(SourceOrganization(source_id=item.id,revision=item.source_revision,nodes=[n.model_dump(mode="json") for n in merged.nodes]))
    for field in ("authors","description"):
        if not getattr(item,field):
            setattr(item,field,raw[field])
    if not item.cover_path and raw["cover"]:
        item.cover_path=files.store(raw["cover"],root,IMAGE_EXTENSIONS)
    session.flush()
    return {"index_documents":imported_indexes,"destination_id":item.id}


def apply(session, world, category, part, files, decisions, templates):
    """Create/reuse source or hierarchy records. Return portable ID mappings for Ledger provenance."""
    items, collections = _records(session, world, category)
    mapping, report = {}, []
    for raw in part["sources"]:
        current = _candidate(items, raw, "title")
        key = "source:" + raw["id"]
        action = decisions.get(category + "/" + key, "keep" if current else "create")
        if current:
            if action == "keep":
                mapping[raw["id"]] = current.id
                mapping["source-" + raw["id"]] = "source-" + current.id
                # Preserve exact matching section IDs. Different section content is not guessed.
                current_nodes = {node.id:node for node in source_workspace.get_organization(session, current).nodes}
                for old_node in raw["nodes"]:
                    node = current_nodes.get(mapping.get(old_node["id"], old_node["id"]))
                    if node is None:
                        continue
                    mapping[old_node["id"]] = node.id
                    for kind, field in (("image","image_asset_id"), ("markdown","markdown_asset_id")):
                        previous = old_node["metadata"].get(field)
                        chosen = getattr(node.metadata, field)
                        if previous and chosen:
                            mapping[previous] = chosen
                report.append({"id": key, "label": raw["title"], "status": "identical" if current.source_sha256 == raw["source_hash"] else "conflict", "action": action})
                continue
            if action not in ("both", "incoming", "merge"):
                raise ValueError("Unsupported source conflict decision")
            if action == "merge" and raw["source_hash"] != current.source_sha256:
                raise ValueError("Different source files cannot be merged; keep both or use incoming")
            if action == "merge":
                report.append({"id": key, "label": raw["title"], "status": "conflict", "action": action,
                               **_merge_source(session, current, raw, files, mapping)})
                continue
        else:
            action = "create"
        ident = current.id if current and action == "incoming" else _id()
        mapping[raw["id"]] = ident
        template_id, template_version = _import_template(session, raw["template"], files, templates)
        if action == "incoming":
            item = current
            for doc in session.scalars(select(Document).where(Document.library_item_id == item.id)):
                doc.is_active = False
            item.source_revision += 1
        else:
            item = Item(id=ident, ontology_id=world, shreckworld_id=None, source_revision=1)
            session.add(item)
        for field in ITEM_FIELDS:
            setattr(item, field, raw[field])
        item.mime_type={".pdf":"application/pdf",".docx":"application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        ".md":"text/markdown",".txt":"text/plain",".html":"text/html",".htm":"text/html"}[raw["file"]["extension"]]
        if action == "both":
            base = raw["title"][:230]
            suffix = 2
            used = {r.title.casefold() for r in items}
            while f"{base} (import {suffix})".casefold() in used:
                suffix += 1
            item.title = f"{base} (import {suffix})"
        item.hierarchy_template_id, item.hierarchy_template_version = template_id, template_version
        item.source_type = TYPES[category]
        item.source_sha256 = raw["source_hash"]
        item.index_status, item.embedding_status = "unindexed", "not_embedded"
        item.index_error = item.embedding_error = item.embedded_at = item.indexing_provenance = None
        root = get_settings().media_root / "ontologies" / str(world) / ident
        item.pdf_path = item.storage_path = files.store(raw["file"], root, SOURCE_EXTENSIONS)
        item.file_size = len(files.assets[raw["file"]["hash"]])
        item.cover_path = files.store(raw["cover"], root, IMAGE_EXTENSIONS) if raw["cover"] else None
        session.flush()
        mapping["source-" + raw["id"]] = "source-" + ident
        # Keep non-root section IDs (they are source-scoped), preserving graph paragraph anchors.
        for node in raw["nodes"]:
            if node["parent_id"] is not None:
                mapping[node["id"]] = node["id"]
        for doc in raw["documents"]:
            mapping[doc["id"]] = _id()
            for group in ("pages", "sections", "blocks"):
                for entry in doc[group]:
                    mapping[entry["id"]] = _id()
            for chunk in _chunks(doc, files.assets):
                mapping[chunk["id"]] = _id()
        for asset in raw["assets"]:
            section_id = mapping.get(asset["section_id"], asset["section_id"])
            asset_id = source_assets.asset_id(ident, section_id, asset["kind"])
            mapping[asset["id"]] = asset_id
            path = files.store(asset["file"], root / "assets" / asset_id, {".md", *IMAGE_EXTENSIONS})
            target = session.get(SourceAsset, asset_id)
            if target:
                target.storage_path, target.content_sha256, target.mime_type = path, asset["file"]["hash"], asset["mime_type"]
            else:
                session.add(SourceAsset(id=asset_id, source_id=ident, section_id=section_id, kind=asset["kind"],
                                        storage_path=path, mime_type=asset["mime_type"], content_sha256=asset["file"]["hash"]))
        imported_indexes = []
        for doc in raw["documents"]:
            imported = _import_document(session, item, doc, mapping, files)
            if imported.is_active and doc.get("index_asset"):
                imported_indexes.append(imported.id)
        if imported_indexes:
            item.index_status, item.embedding_status = "unindexed", "not_embedded"
        organization = _remap(raw["nodes"], mapping)
        session.add(SourceOrganization(source_id=ident, revision=item.source_revision, nodes=organization))
        items.append(item)
        session.flush()
        report.append({"id": key, "label": raw["title"], "status": "conflict" if current else "new", "action": action,
                       "index_documents": imported_indexes, "destination_id": ident})
    for raw in part["collections"]:
        current = _candidate(collections, raw, "name")
        key = "collection:" + raw["id"]
        action = decisions.get(category + "/" + key, "keep" if current else "create")
        if current and action == "keep":
            report.append({"id": key, "label": raw["name"], "status": "conflict", "action": action})
            continue
        template_id, version = _import_template(session, raw["template"], files, templates)
        # One collection per world/template: never mutate another assignment.
        matching = next((r for r in collections if r.hierarchy_template_id == template_id), None)
        if matching and matching is not current:
            raise ValueError("A collection for this hierarchy already exists; choose keep existing")
        if current and action == "both" and matching is current:
            template = session.get(SourceHierarchy, (template_id, version))
            new_template = _id()
            image = files.store(raw["template"]["image"], get_settings().media_root / "hierarchies" / new_template, IMAGE_EXTENSIONS) if raw["template"]["image"] else None
            session.add(SourceHierarchy(id=new_template, version=1, image_path=image, **_fields(template, TEMPLATE_FIELDS)))
            session.flush()
            template_id, version = new_template, 1
        collection = current if current and action in ("merge", "incoming") else SourceCollection(id=_id(), ontology_id=world,
                                                                                                    source_type=TYPES[category], revision=1)
        if collection is current:
            collection.revision += 1
        else:
            session.add(collection)
        collection.hierarchy_template_id, collection.hierarchy_template_version = template_id, version
        if not current or action != "merge":
            collection.name, collection.description, collection.archived = raw["name"], raw["description"], raw["archived"]
        from copy import deepcopy
        nodes = deepcopy(current.nodes or []) if current and action == "merge" else []
        ids = {n["id"] for n in nodes}
        positions = {(n.get("parent_id"), n["order"]) for n in nodes}
        for entry in raw["nodes"]:
            node = _remap({k: v for k, v in entry.items() if k != "artwork"}, mapping)
            if node["id"] in ids:
                if current and action=="merge":
                    existing_node=next(n for n in nodes if n["id"]==node["id"])
                    existing_node["source_ids"]=list(dict.fromkeys([*existing_node.get("source_ids",[]),*node.get("source_ids",[])]))
                    if not existing_node.get("description"):
                        existing_node["description"]=node.get("description")
                    if not existing_node.get("image_key") and entry.get("artwork"):
                        name=uuid4().hex+entry["artwork"]["extension"]
                        files.store(entry["artwork"],get_settings().media_root/"source-collections"/str(world)/collection.id/node["id"],{".png",".jpg",".webp"},filename=name)
                        existing_node["image_key"]=name
                continue
            while (node.get("parent_id"), node["order"]) in positions:
                node["order"] += 1
            if entry.get("artwork"):
                name = uuid4().hex + entry["artwork"]["extension"]
                files.store(entry["artwork"], get_settings().media_root / "source-collections" / str(world) / collection.id / node["id"],
                            {".png", ".jpg", ".webp"}, filename=name)
                node["image_key"] = name
            nodes.append(node)
            ids.add(node["id"])
            positions.add((node.get("parent_id"), node["order"]))
        if collection.source_type == "narrative":
            from app.db.narrative_placements import normalize_narrative_entries
            template = session.get(SourceHierarchy, (template_id, version))
            nodes = normalize_narrative_entries(collection.id, nodes, template.section_types)
        CollectionUpdate(expected_revision=collection.revision, name=collection.name, description=collection.description,
                         archived=collection.archived, nodes=nodes)
        collection.nodes = nodes
        session.flush()
        collections.append(collection)
        report.append({"id": key, "label": raw["name"], "status": "conflict" if current else "new", "action": action})
    return report, mapping

