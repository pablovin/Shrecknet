"""Non-destructive conflict resolution helpers for the package-only workflow."""
from copy import deepcopy
from uuid import uuid4
from fastapi import HTTPException


def choose(decisions, category, key, existing, default="keep"):
    return decisions.get(category+"/"+key, default) if existing else "create"


def new_name(name, used, limit=200):
    for n in range(2, 100000):
        suffix=f" (import {n})"
        candidate=name[:limit-len(suffix)]+suffix
        if candidate.casefold() not in used:
            used.add(candidate.casefold())
            return candidate
    raise HTTPException(422,"No unused imported name available")


def merge(old, incoming):
    """Recursively add missing information; scalar conflicts keep the local value.

    Lists of identified steps/components are merged by stable id or key, not
    simply concatenated into a duplicate program. Unidentified values are
    appended only if new.
    """
    if old is None or old=="":
        return deepcopy(incoming)
    if isinstance(old,dict) and isinstance(incoming,dict):
        return {**deepcopy(incoming),**{k:merge(v,incoming[k]) if k in incoming else deepcopy(v) for k,v in old.items()}}
    if isinstance(old,list) and isinstance(incoming,list):
        out=deepcopy(old)
        for value in incoming:
            match=None
            if isinstance(value,dict):
                for key in ("id","key","name"):
                    if isinstance(value.get(key),str):
                        match=next((i for i,v in enumerate(out) if isinstance(v,dict) and v.get(key)==value[key]),None)
                        break
            if match is not None:
                out[match]=merge(out[match],value)
            elif value not in out:
                out.append(deepcopy(value))
        return out
    return deepcopy(old)


def rewrite_references(value, names, fields):
    if isinstance(value,list):
        return [rewrite_references(v,names,fields) for v in value]
    if isinstance(value,dict):
        result={}
        for key, child in value.items():
            if key in fields:
                if isinstance(child,str): child=names.get(child,child)
                elif isinstance(child,list): child=[names.get(v,v) if isinstance(v,str) else rewrite_references(v,names,fields) for v in child]
            result[key]=rewrite_references(child,names,fields)
        return result
    return value


def rules_import(session, world, pack, principal, decisions, type_names):
    from app.models.game_engine import GameRule
    from app.services import game_rules, game_rule_engine as engine, game_rule_packs as packs
    from app.services.game_engine import now
    existing={r.name:r for r in game_rules.list_rules(session,world)}
    ids={r.id:r.name for r in existing.values()}
    used={name.casefold() for name in existing}|{rule.name.casefold() for rule in pack.rules}
    mapping={}
    planned=[]
    report=[]
    for rule in pack.rules:
        old=existing.get(rule.name)
        action=choose(decisions,"rules",rule.name,old)
        name=new_name(rule.name,used) if action=="both" else rule.name
        ident=str(uuid4()) if action in ("create","both") else old.id
        try:
            same=bool(old and packs._with_calls(old.document,ids)==rule.document and old.description==rule.description)
        except KeyError:
            same=False
        mapping[rule.name]=(name,ident)
        report.append({"id":rule.name,"label":rule.name,"action":action,"status":"identical" if same else "conflict" if old else "new"})
        planned.append((rule,old,action,name,ident))
    destinations={name:r.id for name,r in existing.items()}|{name:ident for name,ident in mapping.values()}
    reference_ids={**destinations,**{name:ident for name,(_,ident) in mapping.items()}}
    table={r.id:{"id":r.id,"name":r.name,"revision":r.revision,"digest":r.digest,"document":r.document}
           for r in existing.values()}
    writes=[]
    for rule,old,action,name,ident in planned:
        if action=="keep": continue
        document=rewrite_references(rule.document,type_names,{"entity","entity_type","source_entity","target_entity","for"})
        document=packs._with_calls(document,reference_ids)
        description=rule.description
        if action=="merge":
            document=merge(old.document,document)
            description=merge(old.description,description)
        stamp=now()
        revision=old.revision+1 if action in ("merge","incoming") else 1
        table[ident]={"id":ident,"name":name,"revision":revision,"digest":engine.digest(document),"document":document}
        writes.append((old,action,ident,name,description,document,stamp,revision))
    # Revalidate existing callers of changed rules too. A replacement must not
    # break a saved rule that the user did not select for import.
    for ident,row in table.items():
        try: engine.validate_document(row["document"],table.get,ident)
        except engine.RuleDocumentError as exc:
            raise HTTPException(422,{"message":"Rule conflict cannot be applied", "rule":row["name"],"errors":exc.errors}) from exc
    blueprint=game_rules.world_blueprint(session,world)
    warnings=[]
    for old,action,ident,name,description,document,stamp,revision in writes:
        warnings.extend({"rule":name,**w} for w in engine.document_warnings(document,blueprint))
        if action in ("incoming","merge"):
            old.document,old.description,old.digest=document,description,engine.digest(document)
            old.revision,old.updated_by,old.updated_at=revision,principal.user_id,stamp
        else:
            session.add(GameRule(id=ident,ontology_id=world,name=name,description=description,document=document,digest=engine.digest(document),
                revision=revision,created_by=principal.user_id,updated_by=principal.user_id,created_at=stamp,updated_at=stamp))
    session.flush()
    return {"records":report,"warnings":warnings}, {name:v[0] for name,v in mapping.items()}


def blueprints_import(session, world, raw, principal, decisions):
    from sqlalchemy import select
    from app.models.ontology_studio import OntologyEntity, OntologyProperty, OntologyRelationship
    from app.services import ontology_bundles as bundles, ontology_studio as studio
    from app.services import content_archive as archive, interface_documents
    from app.schemas.play_interface import KIND_OF_COLUMN
    current=studio.graph(session,world)
    local=bundles.build_bundle(current,"local")
    existing={b["name"].casefold():b for b in local["blueprints"]}
    used=set(existing)|{bp["name"].casefold() for bp in raw["blueprints"]}
    names={}
    actions={}
    records=[]
    for bp in raw["blueprints"]:
        name=bp["name"]
        old=existing.get(name.casefold())
        action=choose(decisions,"blueprints",name,old,"merge")
        actions[name]=action
        names[name]=new_name(name,used) if action=="both" else (old["name"] if old else name)
        records.append({"id":name,"label":name,"status":"identical" if old==bp else "conflict" if old else "new","action":action})
    incoming=deepcopy(raw)
    # The bundle importer handles creation, parent/relationship ID assignment,
    # portable document adoption and revision snapshots.
    for bp in incoming["blueprints"]:
        name=bp["name"]
        action=actions[name]
        old=existing.get(name.casefold())
        if action=="keep" and old:
            bp.clear()
            bp.update(deepcopy(old))
            # The local parent need not be present in the portable selection.
            # Add the parent as a local-only dependency below.
        bp["name"]=names[name]
        bp["parent"]=names.get(bp.get("parent"),bp.get("parent"))
        for field in bundles.DOCUMENTS:
            if field in bp:
                bp[field]=rewrite_references(bp[field],names,{"entity","entity_type","source_entity","target_entity","for"})
    incoming["relationships"]=[r for r in incoming["relationships"] if not (actions.get(r["source"])=="keep" and actions.get(r["target"])=="keep")]
    for relation in incoming["relationships"]:
        relation["source"]=names.get(relation["source"],relation["source"])
        relation["target"]=names.get(relation["target"],relation["target"])
    # Existing-only relation endpoints may be needed to validate a kept parent.
    found={bp["name"].casefold() for bp in incoming["blueprints"]}
    pending=[bp.get("parent") for bp in incoming["blueprints"] if bp.get("parent")]
    while pending:
        parent=pending.pop()
        if parent.casefold() in found: continue
        old=existing.get(parent.casefold())
        if not old: raise HTTPException(422,"Missing Blueprint parent")
        incoming["blueprints"].append(deepcopy(old)); found.add(parent.casefold())
        if old.get("parent"): pending.append(old["parent"])
    bundle=bundles.read_bundle(archive.canonical(incoming))
    revision=studio.stored_graph(session,world)["revision"]
    result=bundles.import_bundle(session,world,bundle,revision,principal.user_id,commit=False)
    owner=studio.root(session,world)
    if owner is None:
        return {"records":records},names
    rows={e.name.casefold():e for e in session.scalars(select(OntologyEntity).where(
        OntologyEntity.root_id==owner.id, OntologyEntity.deleted.is_(False)))}
    changed=False
    for original in raw["blueprints"]:
        name=original["name"]
        action=actions[name]
        if action not in ("incoming","merge"): continue
        entity=rows[names[name].casefold()]
        before=existing[name.casefold()]
        for key in ("description","aliases","ai_generation_allowed"):
            value=original.get(key)
            desired=merge(getattr(entity,key),value) if action=="merge" else value
            if desired!=getattr(entity,key):
                setattr(entity,key,desired);changed=True
        if action=="incoming":
            parent=original.get("parent")
            parent_id=rows[names.get(parent,parent).casefold()].id if parent else None
            if parent_id!=entity.parent_id:
                entity.parent_id=parent_id;changed=True
        props={r.name.casefold():r for r in session.scalars(select(OntologyProperty).where(OntologyProperty.entity_id==entity.id))}
        for prop in original["properties"]:
            row=props.get(prop["name"].casefold())
            if not row: continue
            existing_prop=next((x for x in before["properties"] if x["name"].casefold()==prop["name"].casefold()),None)
            if not existing_prop: continue
            desired=merge(existing_prop,prop) if action=="merge" else prop
            if desired==existing_prop: continue
            for key,v in studio.normalized_property_data(desired).items():
                if key!="name": setattr(row,key,v)
            changed=True
        # Preserve interface history; portable interface documents use their
        # own category instead of overwriting migrated Blueprint columns.
        for field in bundles.DOCUMENTS:
            if field in KIND_OF_COLUMN and interface_documents.source_of(session,world)==interface_documents.INTERFACES:
                continue
            if field in original and original[field]:
                prior=getattr(entity,field)
                value=merge(prior,original[field]) if action=="merge" else original[field]
                if value!=prior:
                    setattr(entity,field,value);changed=True
    relations={(r.source_id,r.name.casefold(),r.target_id):r for r in session.scalars(select(OntologyRelationship).where(OntologyRelationship.root_id==owner.id))}
    reverse={v:k for k,v in names.items()}
    for rel in incoming["relationships"]:
        action=actions.get(reverse.get(rel["source"],rel["source"]))
        if action not in ("incoming","merge"): continue
        row=relations.get((rows[rel["source"].casefold()].id,rel["name"].casefold(),rows[rel["target"].casefold()].id))
        if row:
            for field in ("description","cardinality","inverse_name","shared","ai_generation_allowed"):
                if field in rel:
                    old=getattr(row,field)
                    value=merge(old,rel[field]) if action=="merge" else rel[field]
                    if old!=value: setattr(row,field,value);changed=True
    if changed:
        session.flush()
        graph=studio.graph(session,world)
        by_id={e["id"]:e for e in graph["entities"]}
        for entity in by_id.values():
            seen=set()
            while entity.get("parent_id"):
                if entity["id"] in seen: raise HTTPException(422,"Blueprint conflict creates an inheritance cycle")
                seen.add(entity["id"])
                entity=by_id[entity["parent_id"]]
        studio.snapshot(session,owner,principal.user_id)
        session.flush()
    return {"records":records, "created":result["created"],"conflicts":result["conflicts"]},names
