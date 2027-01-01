"""World-scoped portable Ledger data, without user ownership or table assignments."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from uuid import uuid4
from urllib.parse import urlsplit, unquote

from app.schemas.knowledge_graph import KGObjectCreate
from app.schemas.knowledge_graph_transfer import KGTransferObject
from app.schemas.scene_dossier import StoredSceneImage
from app.schemas.ledger_world import GalleryImage
from app.services import knowledge_graph_rules as rules, knowledge_graph_transfer as transfer
from app.services.knowledge_graph_service import KGInvalid, KGForbidden, KGConflict, _is_admin, _now, _normalized_name
from app.services.knowledge_graph_store import _OBJECT_FIELDS, _object, encode_values, KnowledgeGraphStore, LinkRejected, RevisionConflict
from app.services.legacy_graph_store import EVENTS, rows, create_ledger, lock_world
from app.services.media_service import SCENE_GALLERY_DIRECTORY

EVENT_FIELDS = ("name", "description", "gm_only", "temporal_type", "boundary_type", "independence_status",
                "source_id", "source_section_id", "source_markdown_asset_id", "source_provenance_json")
MAX_ASSET = 30 * 1024 * 1024


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()).hexdigest()


async def _scope(kg, world, actor):
    if not _is_admin(actor):
        raise KGForbidden("Only administrators may transfer world content")
    await kg._require_ontology(world)


async def snapshot(tx, world):
    objects = await rows(tx, f"MATCH (o:KGObject {{ontology_id:$world}}) RETURN {_OBJECT_FIELDS},o.gallery_images AS gallery ORDER BY id", world=world)
    events = await rows(tx, f"""CALL {{ {EVENTS} }}
        RETURN kind, event.id AS id, scene.id AS scene_id, properties(event) AS node ORDER BY kind,id""", world=world)
    links = await rows(tx, """MATCH (s:KGObject {ontology_id:$world})-[r:KG_RELATES]->(t:KGObject {ontology_id:$world})
        RETURN s.entity_instance_id AS source,t.entity_instance_id AS target,r.relationship_id AS relationship ORDER BY source,target,relationship""", world=world)
    narrative = await rows(tx, f"""CALL {{ {EVENTS} }}
        MATCH (event)-[r:RELATES_TO_LEDGER]->(o:KGObject {{ontology_id:$world}})
        RETURN event.id AS event, o.entity_instance_id AS ledger,coalesce(r.label,'related to') AS label,
        coalesce(r.suppressed,false) AS suppressed,coalesce(r.manual,false) AS manual ORDER BY event,ledger,label""", world=world)
    chronology = await rows(tx, f"""CALL {{ {EVENTS} }}
        MATCH (event)-[:FOLLOWED_BY]->(n) WHERE toInteger(n.ontology_id)=$world
        RETURN event.id AS source,n.id AS target ORDER BY source,target""", world=world)
    return objects, events, links, narrative, chronology


def _inventory(data):
    objects, events, *_ = data
    return [{"id": "ledger:"+r["id"], "label": r["alias"]} for r in objects] + [
        {"id": r["kind"]+":"+r["id"], "label": r["node"].get("name") or r["id"]} for r in events]


async def catalog(kg, world, actor):
    await _scope(kg, world, actor)
    return _inventory(await snapshot(kg.store.session, world))


class Media:
    def __init__(self, media, assets=None, preview=False):
        self.media, self.assets, self.preview = media, assets if assets is not None else {}, preview
        self.created = []

    def export_path(self, path):
        target = path.resolve()
        if self.media.base_path.resolve() not in target.parents or not target.is_file():
            raise KGInvalid("Missing Ledger or scene media")
        with target.open("rb") as stream:
            raw = stream.read(MAX_ASSET+1)
        if len(raw) > MAX_ASSET:
            raise KGInvalid("Ledger image exceeds package limit")
        key = hashlib.sha256(raw).hexdigest()
        self.assets[key] = base64.b64encode(raw).decode()
        return "asset:"+key

    def export_url(self, url):
        if not url:
            return None
        prefix = self.media._build_url(Path("knowledge-graph")).rsplit("/",1)[0] + "/"
        if url.startswith(prefix):
            return self.export_path(self.media.base_path / url[len(prefix):])
        # Recognize the local upload route even if the public hostname changed.
        parsed=urlsplit(url)
        path=unquote(parsed.path)
        if "/media/" in path:
            relative=path.split("/media/",1)[1]
            target=(self.media.base_path/relative).resolve()
            if self.media.base_path.resolve() in target.parents and target.is_file():
                return self.export_path(target)
        # External addresses remain references; never make outbound requests.
        if parsed.scheme in ("https","http") and parsed.netloc and not parsed.username and not parsed.password:
            return url
        raise KGInvalid("Unsupported Ledger image reference")

    def decode(self, value):
        key = value[6:]
        try:
            raw = base64.b64decode(self.assets[key], validate=True)
        except (ValueError, KeyError) as exc:
            raise KGInvalid("Missing or invalid Ledger image") from exc
        if not raw or len(raw)>MAX_ASSET or hashlib.sha256(raw).hexdigest()!=key:
            raise KGInvalid("Ledger asset failed integrity check")
        return raw

    def import_url(self, value, directory="knowledge-graph", filename_only=False):
        if value is None:
            return None
        if not isinstance(value, str):
            raise KGInvalid("Invalid image reference")
        if not value.startswith("asset:"):
            parsed=urlsplit(value)
            if not filename_only and parsed.scheme in ("https","http") and parsed.netloc and not parsed.username and not parsed.password:
                return value
            raise KGInvalid("Invalid image reference")
        raw = self.decode(value)
        # Re-encode validated images using the application's ordinary image decoder.
        try:
            image = self.media._decode(raw)
        except Exception as exc:
            raise KGInvalid("Invalid package image") from exc
        path = Path(directory) / (uuid4().hex+".webp")
        target = self.media.base_path / path
        if not self.preview:
            target.parent.mkdir(parents=True, exist_ok=True)
            self.created.append(target)
            image.save(target, "WEBP")
        return path.name if filename_only else self.media._build_url(path)

    def rollback(self):
        for path in self.created:
            path.unlink(missing_ok=True)

    def values(self, bp, entity_id, values, importing=False):
        transform = self.import_url if importing else self.export_url
        for name, entry in values.items():
            prop = bp.property_named(entity_id, name)
            if prop is None:
                continue
            slots = rules.slot_spec(prop)
            for slot, value in list(entry.items()):
                spec = slots.get(slot, {})
                if value is None:
                    continue
                if spec.get("type") == "image" or (slot == rules.CURRENT_VALUE and prop.get("data_type") == "image"):
                    entry[slot] = [transform(v) for v in value] if isinstance(value, list) else transform(value)
                if slot == rules.CURRENT_VALUE and isinstance(value, list):
                    fields = rules.entry_fields(prop) or {}
                    for item in value:
                        if isinstance(item, dict):
                            for field, info in fields.items():
                                if info.get("type") == "image" and item.get(field):
                                    item[field] = transform(item[field])
        return values


def reference_slots(bp, entity, values, transform):
    """Only typed references are remapped; unrelated text is never rewritten."""
    for name,entry in values.items():
        prop=bp.property_named(entity,name)
        if not prop: continue
        specs=rules.slot_spec(prop)
        for slot,value in list(entry.items()):
            if value is None: continue
            if (slot==rules.CURRENT_VALUE and prop.get("data_type")=="reference") or specs.get(slot,{}).get("type")=="reference":
                entry[slot]=[transform(v) for v in value] if isinstance(value,list) else transform(value)
            if slot==rules.CURRENT_VALUE and isinstance(value,list):
                fields=rules.entry_fields(prop) or {}
                for row in value:
                    if isinstance(row,dict):
                        for field,info in fields.items():
                            if info.get("type")=="reference" and row.get(field):
                                row[field]=transform(row[field])
    return values


def select_part(part, selected):
    keys = set(selected)
    known = {"ledger:"+r["ref"] for r in part["objects"]} | {r["kind"]+":"+r["id"] for r in part["events"]}
    if keys-known:
        raise KGInvalid("Unknown selected Ledger records")
    objects = {k[7:] for k in keys if k.startswith("ledger:")}
    events = {k.split(":",1)[1] for k in keys if not k.startswith("ledger:")}
    changed = True
    while changed:
        before = len(objects),len(events)
        for link in part["links"]:
            if {link["source"],link["target"]}&objects:
                objects.update((link["source"],link["target"]))
        for event in part["events"]:
            if event["id"] in events or event["scene_id"] in events:
                events.update((event["id"],event["scene_id"]))
        for link in part["chronology"]:
            if {link["source"],link["target"]}&events:
                events.update((link["source"],link["target"]))
        for link in part["narrative"]:
            if link["ledger"] in objects or link["event"] in events:
                objects.add(link["ledger"]); events.add(link["event"])
        for obj in part["objects"]:
            if obj["ref"] in objects:
                objects.update(obj.get("ledger_refs",[]))
                for image in obj["gallery"]:
                    if image.get("context_id"):
                        if image.get("context_kind") in ("scene","milestone"):
                            events.add(image["context_id"])
                        elif image.get("context_kind")=="ledger":
                            objects.add(image["context_id"])
        for event in part["events"]:
            if event["id"] in events:
                for image in event.get("gallery",[]):
                    objects.update(image.get("ledger_ids",[]))
                    if image.get("milestone_id"): events.add(image["milestone_id"])
        changed = before != (len(objects),len(events))
    if objects-{r["ref"] for r in part["objects"]} or events-{r["id"] for r in part["events"]}:
        raise KGInvalid("Missing Ledger dependency")
    return {"objects":[r for r in part["objects"] if r["ref"] in objects],
            "events":[r for r in part["events"] if r["id"] in events],
            "links":[r for r in part["links"] if r["source"] in objects and r["target"] in objects],
            "narrative":[r for r in part["narrative"] if r["ledger"] in objects and r["event"] in events],
            "chronology":[r for r in part["chronology"] if r["source"] in events and r["target"] in events]}


async def export(kg, world, actor, token, media, selected):
    await _scope(kg, world, actor)
    bp = await kg._blueprint(world, token)
    raw = await snapshot(kg.store.session, world)
    objects, events, links, narrative, chronology = raw
    m = Media(media)
    part = {"objects":[], "events":[], "links":[], "narrative":narrative,"chronology":chronology}
    gallery_urls = {}
    invalid_objects={}
    invalid_relationships=set()
    object_ids={r["id"] for r in objects}
    for row in objects:
        obj = _object(row)
        name = bp.name_of(obj["entity_id"])
        if not name or obj["entity_id"] not in bp.entities:
            invalid_objects[obj["id"]]="Ledger uses a retired Blueprint: "+obj["alias"]
            name=name or obj["entity_id"]
            values={}
        else:
            omitted = []
            values = transfer.export_values(bp,obj,omitted)
            if omitted:
                invalid_objects[obj["id"]]="Ledger has incompatible Blueprint fields: "+obj["alias"]
        for property_name, portable in values.items():
            prop=bp.property_named(obj["entity_id"],property_name)
            if prop and rules.entry_fields(prop) is not None:
                original=obj["values"].get(prop["id"],{}).get(rules.CURRENT_VALUE)
                exported=portable.get(rules.CURRENT_VALUE)
                if isinstance(original,list) and isinstance(exported,list):
                    for before,after in zip(original,exported):
                        if isinstance(before,dict) and isinstance(after,dict) and before.get("id"):
                            after["id"]=before["id"]
        galleries = []
        for raw_image in row.get("gallery") or []:
            image = json.loads(raw_image)
            gallery_urls[(obj["id"],image["id"])] = image["url"]
            galleries.append({k:image.get(k) for k in ("id","url","caption","context_kind","context_id","created_at")})
        references=[]
        def remember(value):
            if isinstance(value,str) and value in object_ids:
                references.append(value)
            return value
        reference_slots(bp,obj["entity_id"],values,remember)
        part["objects"].append({"ref":obj["id"],"entity":name,"alias":obj["alias"],"text":obj["text"],
            "node_avatar_url":obj["node_avatar_url"],"values":values,"gm_only":obj["gm_only"],"gallery":galleries,
            "ledger_refs":sorted(set(references))})
    for row in events:
        node = row["node"]
        galleries = []
        for raw_image in node.get("scene_gallery_images") or []:
            image = StoredSceneImage.model_validate_json(raw_image).model_dump()
            galleries.append(image)
        part["events"].append({"id":row["id"],"kind":row["kind"],"scene_id":row["scene_id"],"container_ref":node.get("instance_id") or row["scene_id"],"observation_group":node.get("observation_group_id"),
            **{k:node.get(k) for k in EVENT_FIELDS},"gallery":galleries,"cover_id":node.get("scene_gallery_cover")})
    for link in links:
        rel = bp.relationships.get(link["relationship"])
        if rel is None:
            invalid_relationships.add(link["relationship"])
        part["links"].append({**link,"relationship":rel["name"] if rel else link["relationship"]})
    part=select_part(part,selected)
    if any(link["relationship"] in invalid_relationships for link in part["links"]):
        raise KGInvalid("Selected Ledger relationship uses a retired Blueprint")
    for obj in part["objects"]:
        if obj["ref"] in invalid_objects:
            raise KGInvalid(invalid_objects[obj["ref"]])
        obj["node_avatar_url"]=m.export_url(obj["node_avatar_url"])
        entity=bp.entity_named(obj["entity"])
        m.values(bp,entity["id"],obj["values"])
        for image in obj["gallery"]:
            image["url"]=m.export_url(image["url"])
    for ev in part["events"]:
        for image in ev["gallery"]:
            if image.get("source_ledger_id"):
                url=gallery_urls.get((image["source_ledger_id"],image["source_image_id"]))
                if not url:
                    raise KGInvalid("Missing original scene gallery image")
                asset=m.export_url(url)
            else:
                filename=image.get("filename")
                if not filename or Path(filename).name!=filename:
                    raise KGInvalid("Invalid scene gallery filename")
                asset=m.export_path(media.base_path/SCENE_GALLERY_DIRECTORY/filename)
            if not asset.startswith("asset:"):
                raise KGInvalid("Scene gallery image must be locally stored")
            image["asset"]=asset
            for key in ("filename","source_ledger_id","source_image_id"):
                image.pop(key,None)
    return {"part":part,"assets":m.assets}


def _match(rows_, identifier, name, field, predicate=lambda row: True):
    exact = [r for r in rows_ if r["id"]==identifier and predicate(r)]
    if exact:
        return exact[0]
    matches = [r for r in rows_ if predicate(r) and (r.get(field) or "").casefold()==(name or "").casefold()]
    if len(matches)>1:
        raise KGInvalid("Ambiguous duplicate: "+str(name))
    return matches[0] if matches else None


def _merge(old, new):
    """Add missing fields and unique list entries, retaining conflicting local scalars."""
    if old is None or old=="":
        return new
    if isinstance(old,dict) and isinstance(new,dict):
        return {**new,**{k:_merge(v,new[k]) if k in new else v for k,v in old.items()}}
    if isinstance(old,list) and isinstance(new,list):
        return merge_lists(old,new)
    return old


def merge_lists(old,new):
    result=list(old)
    for value in new:
        match=next((i for i,row in enumerate(result) if isinstance(row,dict) and isinstance(value,dict)
                    and value.get("id") and row.get("id")==value["id"]),None)
        if match is not None:
            result[match]=_merge(result[match],value)
        elif value not in result:
            result.append(value)
    return result

def _choose(decisions, key, match):
    value=decisions.get("ledgers/"+key,"keep" if match else "create")
    if value not in ("keep","incoming","merge","both","create"):
        raise KGInvalid("Invalid Ledger conflict decision")
    return value if match else "create"


def _event_name(row):
    return row["node"].get("name") or row["id"]


def _remap_source(ev, source_mapping, source_revisions):
    result={k:ev.get(k) for k in EVENT_FIELDS}
    for key in ("source_id","source_section_id","source_markdown_asset_id"):
        if result[key]:
            if result[key] not in source_mapping:
                raise KGInvalid("Narrative import requires matching source and section dependencies")
            result[key]=source_mapping[result[key]]
    if result.get("source_provenance_json"):
        try:
            provenance=json.loads(result["source_provenance_json"])
            allowed=("source_id","section_id","markdown_asset_id","source_revision","source_paragraphs_absolute",
                     "start_paragraph","end_paragraph","provenance_status")
            provenance={k:v for k,v in provenance.items() if k in allowed}
            for key,field in (("source_id","source_id"),("section_id","source_section_id"),("markdown_asset_id","source_markdown_asset_id")):
                if key in provenance: provenance[key]=result[field]
            if result["source_id"] in source_revisions:
                provenance["source_revision"]=source_revisions[result["source_id"]]
            result["source_provenance_json"]=json.dumps(provenance,ensure_ascii=False)
        except (ValueError,TypeError) as exc:
            raise KGInvalid("Invalid scene source provenance") from exc
    return result


async def apply(kg, world, actor, token, media, payload):
    """Preview rolls back the graph transaction; confirmed jobs use a durable graph receipt."""
    await _scope(kg,world,actor)
    preview=payload.get("preview") is True
    key=payload.get("job_id")
    if not preview and (not isinstance(key,str) or len(key)>128):
        raise KGInvalid("A package job identifier is required")
    bp=rules.BlueprintView(payload["blueprint"]) if preview else await kg._blueprint(world,token)
    part=payload["part"]
    decisions=payload.get("decisions",{})
    source_mapping=payload.get("source_mapping",{})
    source_revisions=payload.get("source_revisions",{})
    incompatible_sources=set(payload.get("incompatible_sources",[]))
    assets=payload.get("assets",{})
    m=Media(media,assets,preview)
    # Strictly scope the portable data to allowed record types and known dependency IDs.
    if not isinstance(part,dict) or set(part)!={"objects","events","links","narrative","chronology"}:
        raise KGInvalid("Invalid Ledger package")
    identifiers=[r["ref"] for r in part["objects"]]+[r["id"] for r in part["events"]]
    if len(identifiers)>20000 or len(set(identifiers))!=len(identifiers):
        raise KGInvalid("Duplicate or excessive Ledger records")
    part=select_part(part,["ledger:"+r["ref"] for r in part["objects"]]+[r["kind"]+":"+r["id"] for r in part["events"]])
    receipt_digest=digest({"part":part,"decisions":decisions,"sources":source_mapping,"source_revisions":source_revisions,"incompatible_sources":sorted(incompatible_sources)})
    tx=await kg.store.session.begin_transaction()
    try:
        # Receipt and all graph writes share one transaction.
        await lock_world(tx,world)
        if not preview:
            receipts=await rows(tx,"MATCH (r:KGContentPackageReceipt {ontology_id:$world,key:$key}) RETURN r.digest AS digest,r.result AS result",world=world,key=key)
            if receipts:
                if receipts[0]["digest"]!=receipt_digest:
                    raise KGConflict("Package receipt does not match the request")
                await tx.rollback()
                return json.loads(receipts[0]["result"])
        current=await snapshot(tx,world)
        current_objects,current_events,current_links,*_=current
        state=digest(current)
        if not preview and payload.get("state")!=state:
            raise KGConflict("Ledger changed since preview; review package again")
        objects=[_object(r) for r in current_objects]
        if preview:
            for obj in objects:
                if obj["entity_id"] not in bp.entities:
                    raise KGInvalid("Blueprint change removes a live Ledger type")
                _, problems = rules.validate_written_values(bp,obj["entity_id"],obj["values"])
                if problems:
                    raise KGInvalid("Blueprint conflict would invalidate existing Ledger values: "+obj["alias"])
            for rel in current_links:
                by_id={o["id"]:o for o in objects}
                definition=bp.relationships.get(rel["relationship"])
                if definition is None or not bp.is_a(by_id[rel["source"]]["entity_id"],definition["source_id"]) or not bp.is_a(by_id[rel["target"]]["entity_id"],definition["target_id"]):
                    raise KGInvalid("Blueprint conflict would invalidate an existing Ledger link")
        for row in current_events:
            row["name"]=_event_name(row)
        mapping={}
        report=[]
        new_objects={}
        actions={}
        gallery_updates=[]
        event_updates=[]
        observation_groups={}
        now=_now()
        object_plan=[]
        for raw in part["objects"]:
            item=KGTransferObject.model_validate({k:v for k,v in raw.items() if k not in ("gallery","ledger_refs")})
            entity=bp.entity_named(item.entity)
            if not entity: raise KGInvalid("Missing Blueprint "+item.entity)
            entity_id=entity["id"]
            match=_match(objects,item.ref,item.alias,"alias",lambda r:r["entity_id"]==entity_id)
            action=_choose(decisions,"ledger:"+item.ref,match)
            actions[item.ref]=action
            ident=match["id"] if match and action!="both" else str(uuid4())
            mapping[item.ref]=ident
            report.append({"id":"ledger:"+item.ref,"label":item.alias,"status":"conflict" if match else "new","action":action})
            object_plan.append((raw,item,entity_id,match,action,ident))
        for raw,item,entity_id,match,action,ident in object_plan:
            if action=="keep":
                new_objects[ident]=match
                continue
            omitted=[]
            values=transfer.import_values(bp,entity_id,item,omitted)
            if omitted: raise KGInvalid("Incompatible values for "+item.alias)
            # Convert image slots on the portable name representation, then validate remapped values.
            value_names=m.values(bp,entity_id,item.values,importing=True)
            value_names=reference_slots(bp,entity_id,value_names,lambda v:mapping.get(v,source_mapping.get(v,v)))
            values=transfer.import_values(bp,entity_id,item.model_copy(update={"values":value_names}),omitted)
            if omitted: raise KGInvalid("Incompatible values for "+item.alias)
            for name,portable in value_names.items():
                prop=bp.property_named(entity_id,name)
                if prop and rules.entry_fields(prop) is not None:
                    source_entries=portable.get(rules.CURRENT_VALUE)
                    normalized=values.get(prop["id"],{}).get(rules.CURRENT_VALUE)
                    if isinstance(source_entries,list) and isinstance(normalized,list):
                        for before,after in zip(source_entries,normalized):
                            if isinstance(before,dict) and isinstance(after,dict) and before.get("id"):
                                after["id"]=before["id"]
            avatar=m.import_url(item.node_avatar_url)
            if match and action=="merge":
                values=_merge(match["values"],values)
                avatar=match.get("node_avatar_url") or avatar
            alias=item.alias if action!="both" else (item.alias[:165]+" (import "+ident[:8]+")")
            text=item.text if action!="merge" or not match.get("text") or item.text in match["text"] else match["text"]+"\n\n"+item.text
            node=kg._new_node(world,KGObjectCreate(entity_id=entity_id,alias=alias,text=text,values=values,
                       node_avatar_url=avatar,gm_only=bool(item.gm_only or (match and match.get("gm_only")))),
                       bp,owner_id=actor.id,actor=actor)
            if match and action in ("merge","incoming"):
                changes={k:node[k] for k in ("alias","normalized_name","text","properties","node_avatar_url","gm_only","updated_by","updated_at","blueprint_revision")}
                updated=await KnowledgeGraphStore._update(tx,world,ident,match["revision"],changes)
                if updated is None: raise KGConflict("Ledger disappeared")
                new_objects[ident]=updated
            else:
                node["entity_instance_id"]=ident
                await create_ledger(tx,node)
                new_objects[ident]=kg._as_object(node)
            gallery_updates.append((raw,ident,action,match))
        # Allocate scene IDs first, then milestones scoped to the mapped scene.
        for ev in sorted(part["events"],key=lambda r:0 if r["kind"]=="scene" else 1):
            if ev["kind"] not in ("scene","milestone"): raise KGInvalid("Invalid narrative event kind")
            name=ev.get("name") or ev["id"]
            parent=mapping.get(ev["scene_id"])
            if ev["kind"]=="milestone" and not parent: raise KGInvalid("Missing milestone parent")
            mapped_source=source_mapping.get(ev.get("source_id"))
            match=_match(current_events,ev["id"],name,"name",lambda r:r["kind"]==ev["kind"] and
                (r["id"]==ev["id"] or (r["node"].get("source_id")==mapped_source and (ev["kind"]=="scene" or r["scene_id"]==parent))))
            action=_choose(decisions,ev["kind"]+":"+ev["id"],match)
            actions[ev["id"]]=action
            ident=match["id"] if match and action!="both" else str(uuid4())
            mapping[ev["id"]]=ident
            report.append({"id":ev["kind"]+":"+ev["id"],"label":name,"status":"conflict" if match else "new","action":action})
            if action=="keep": continue
            if ev.get("source_id") in incompatible_sources:
                raise KGInvalid("Scene source differs from the kept local source; use incoming source or keep both")
            node=_remap_source(ev,source_mapping,source_revisions)
            node["gm_only"]=bool(node.get("gm_only") or (match and match["node"].get("gm_only")))
            if action=="merge":
                node={k:_merge(match["node"].get(k),v) for k,v in node.items()}
                node["gm_only"]=bool(ev.get("gm_only") or match["node"].get("gm_only"))
            if ev["kind"]=="scene" and ev.get("observation_group"):
                node["observation_group_id"]=observation_groups.setdefault(ev["observation_group"],str(uuid4()))
            node.update(id=ident,ontology_id=world,updated_at=now)
            if action=="both": node["name"]=name+" (import "+ident[:8]+")"
            if match and action in ("incoming","merge"):
                label="Scene" if ev["kind"]=="scene" else "Milestone"
                await (await tx.run(f"MATCH (e:{label} {{id:$id}}) WHERE toInteger(e.ontology_id)=$world SET e += $node",id=ident,world=world,node=node)).consume()
            else:
                node.update(created_at=now,created_by_type="human",created_by_author=str(actor.id))
                if ev["kind"]=="scene":
                    owner="content-package:"+str(node.get("source_id") or (key or "preview")+":"+str(ev.get("container_ref") or ident))
                    owner_id=str(uuid4())
                    result=await rows(tx,"""MERGE (p:OntologyInstance {ontology_id:$world,atlas_creation_request:$owner})
                        ON CREATE SET p.instance_id=$owner_id,p.name=$name,p.created_at=$now,p.updated_at=$now
                        CREATE (p)-[:HAS_SCENE]->(e:Scene) SET e=$node,e.instance_id=p.instance_id RETURN e.id AS id""",
                        world=world,owner=owner,owner_id=owner_id,name=name,now=now,node=node)
                else:
                    result=await rows(tx,"""MATCH (p:OntologyInstance)-[:HAS_SCENE]->(s:Scene {id:$parent})
                        WHERE toInteger(p.ontology_id)=$world AND toInteger(s.ontology_id)=$world
                        CREATE (s)-[:CONTAINS]->(e:Milestone) SET e=$node,e.instance_id=p.instance_id,
                        e.scene_id=s.id,e.gm_only=coalesce(s.gm_only,false) OR $private RETURN e.id AS id""",
                        world=world,parent=parent,node=node,private=node["gm_only"])
                if len(result)!=1: raise KGInvalid("Unable to create narrative event")
            event_updates.append((ev,ident,action,match))
        for raw,ident,action,match in gallery_updates:
            images=[]
            if action=="merge":
                images=list(next(r for r in current_objects if r["id"]==ident).get("gallery") or [])
            for image in raw["gallery"]:
                img={k:image.get(k) for k in ("caption","context_kind","context_id","created_at")}
                if img["context_id"]:
                    if img["context_id"] not in mapping: raise KGInvalid("Missing gallery context")
                    img["context_id"]=mapping[img["context_id"]]
                img["url"]=m.import_url(image["url"])
                img["id"]=str(uuid4())
                images.append(GalleryImage.model_validate(img).model_dump_json())
            if len(images)>100:
                raise KGInvalid("Merged Ledger gallery exceeds its image limit")
            await (await tx.run("MATCH (o:KGObject {ontology_id:$world,entity_instance_id:$id}) SET o.gallery_images=$images",world=world,id=ident,images=images)).consume()
        for ev,ident,action,match in event_updates:
            if ev["kind"]!="scene": continue
            old=match["node"] if match else {}
            images=list(old.get("scene_gallery_images") or []) if action=="merge" else []
            image_ids={}
            for image in ev["gallery"]:
                img={k:image.get(k) for k in ("caption","gm_only","created_at")}
                img["id"]=str(uuid4()); image_ids[image["id"]]=img["id"]
                img["milestone_id"]=mapping[image["milestone_id"]] if image.get("milestone_id") else None
                img["ledger_ids"]=[mapping[i] for i in image.get("ledger_ids",[])]
                img["filename"]=m.import_url(image["asset"],SCENE_GALLERY_DIRECTORY,True)
                images.append(StoredSceneImage.model_validate(img).model_dump_json())
            if len(images)>100:
                raise KGInvalid("Merged scene gallery exceeds its image limit")
            cover=(old.get("scene_gallery_cover") if action=="merge" else None) or image_ids.get(ev.get("cover_id"))
            await (await tx.run("""MATCH (s:Scene {id:$id}) WHERE toInteger(s.ontology_id)=$world
                SET s.scene_gallery_images=$images,s.scene_gallery_revision=coalesce(s.scene_gallery_revision,0)+1,s.scene_gallery_cover=$cover""",
                world=world,id=ident,images=images,cover=cover)).consume()
        for link in part["links"]:
            if actions[link["source"]]=="keep" and actions[link["target"]]=="keep": continue
            source,target=new_objects[mapping[link["source"]]],new_objects[mapping[link["target"]]]
            rel=bp.relationship_named(link["relationship"],source["entity_id"],target["entity_id"])
            if not rel: raise KGInvalid("Missing Ledger relationship "+link["relationship"])
            edge=kg._new_link(rel["id"],source,target,bp,actor)
            try:
                await KnowledgeGraphStore._create_link(tx,world,edge.source_id,edge.target_id,edge.link,edge.single)
            except LinkRejected as exc:
                if exc.reason!="duplicate": raise KGConflict("Ledger relationship cardinality conflict") from exc
                await (await tx.run("MATCH (o:KGObject {ontology_id:$world,entity_instance_id:$id}) REMOVE o._kg_lock",world=world,id=edge.source_id)).consume()
        for link in part["narrative"]:
            event,ledger=mapping[link["event"]],mapping[link["ledger"]]
            if actions[link["event"]]=="keep" and actions[link["ledger"]]=="keep": continue
            await (await tx.run("""MATCH (e {id:$event}),(o:KGObject {ontology_id:$world,entity_instance_id:$ledger})
                WHERE (e:Scene OR e:Milestone) AND toInteger(e.ontology_id)=$world
                MERGE (e)-[r:RELATES_TO_LEDGER {label:$label}]->(o)
                ON CREATE SET r.manual=$manual,r.suppressed=$suppressed,r.created_at=$now,r.created_by=$actor""",
                world=world,event=event,ledger=ledger,label=link["label"],manual=bool(link["manual"]),
                suppressed=bool(link["suppressed"]),now=now,actor=actor.id)).consume()
        for link in part["chronology"]:
            if actions[link["source"]]=="keep" and actions[link["target"]]=="keep": continue
            await (await tx.run("""MATCH (a {id:$source}),(b {id:$target})
                WHERE (a:Scene AND b:Scene OR a:Milestone AND b:Milestone)
                AND toInteger(a.ontology_id)=$world AND toInteger(b.ontology_id)=$world
                AND NOT EXISTS { MATCH (a)-[:FOLLOWED_BY]->(n) WHERE n<>b }
                AND NOT EXISTS { MATCH (b)-[:PRECEDED_BY]->(p) WHERE p<>a }
                AND NOT EXISTS { MATCH (b)-[:FOLLOWED_BY*1..]->(a) }
                MERGE (a)-[:FOLLOWED_BY]->(b) MERGE (b)-[:PRECEDED_BY]->(a)""",
                world=world,source=mapping[link["source"]],target=mapping[link["target"]])).consume()
        result={"records":report,"state":state}
        if preview:
            await tx.rollback()
        else:
            await (await tx.run("""CREATE (r:KGContentPackageReceipt {ontology_id:$world,key:$key,digest:$digest,result:$result})""",
                world=world,key=key,digest=receipt_digest,result=json.dumps(result))).consume()
            await tx.commit()
        return result
    except Exception:
        await tx.rollback()
        m.rollback()
        raise
