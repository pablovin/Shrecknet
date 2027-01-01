"""Portable interface drafts and immutable publication history."""
from sqlalchemy import select
from fastapi import HTTPException
from app.models.play_interfaces import PlayInterface, PlayInterfaceVersion, PlayInterfaceSource
from app.services import play_interfaces as interfaces, interface_documents as documents, ontology_studio as studio
from app.services.game_rule_engine import Blueprint, digest
from app.services.game_engine import now
from app.services.content_conflicts import choose, merge, rewrite_references


def export(session, world):
    result=[]
    bp=Blueprint(studio.stored_graph(session,world))
    for row in session.scalars(select(PlayInterface).where(PlayInterface.ontology_id==world)):
        versions=[]
        published=None
        for version in sorted(interfaces.versions(session,row),key=lambda v:v.number):
            types=[bp.entities[e]["name"] for e in version.entity_ids if e in bp.entities]
            body=documents.current(version.document["body"],version.resolved_refs["refs"],bp,
                                   lambda:documents.rule_names(session,world))
            doc={**version.document,"for":types,"body":body}
            versions.append({"number":version.number,"document":doc})
            if row.published_version_id==version.id:
                published=version.number
        result.append({"document":row.draft,"is_default":row.is_default,"enabled":row.enabled,
                       "versions":versions,"published":published})
    return result


def validate(item):
    if not isinstance(item,dict) or set(item)-{"document","is_default","enabled","versions","published"} or type(item["is_default"]) is not bool:
        raise ValueError("Invalid interface collection")
    about=interfaces.envelope(item["document"])
    if "enabled" in item and type(item["enabled"]) is not bool:
        raise ValueError("Invalid interface enabled flag")
    versions=item.get("versions",[])
    nums=set()
    for version in versions:
        if set(version)!={"number","document"} or type(version["number"]) is not int or version["number"] in nums:
            raise ValueError("Invalid interface history")
        nums.add(version["number"])
        published=interfaces.envelope(version["document"])
        if published.key!=about.key or published.kind!=about.kind:
            raise ValueError("Inconsistent interface version")
    if item.get("published") is not None and item["published"] not in nums:
        raise ValueError("Missing selected publication")
    return about


def apply(session, world, principal, items, decisions, type_names, rule_names):
    if documents.source_of(session,world)==documents.BLUEPRINT:
        # Empty/new worlds can safely use the registry. Never silently hide
        # existing legacy Blueprint documents, which require explicit migration.
        plan=interfaces.migration(session,world)
        if plan["create"] or plan["blocked"] or plan["kept"]:
            raise HTTPException(409,"Migrate existing Blueprint interfaces before importing interfaces")
        setting=session.get(PlayInterfaceSource,world)
        if setting is None:
            session.add(PlayInterfaceSource(ontology_id=world,source=documents.INTERFACES,updated_by=principal.user_id))
        else:
            setting.source=documents.INTERFACES
            setting.updated_by=principal.user_id
        session.flush()
    existing={row.key:row for row in session.scalars(select(PlayInterface).where(PlayInterface.ontology_id==world))}
    records=[]
    used=set(existing)
    for item in items:
        about=validate(item)
        old=existing.get(about.key)
        action=choose(decisions,"interfaces",about.key,old)
        records.append({"id":about.key,"key":about.key,"label":about.title,"action":action,
                        "status":"identical" if old and old.draft==item["document"] else "conflict" if old else "new"})
        if action=="keep": continue
        key=about.key
        if action=="both":
            n=2
            while f"{key[:88]}-import-{n}" in used: n+=1
            key=f"{key[:88]}-import-{n}"
        used.add(key)
        def rewrite(doc):
            doc=rewrite_references(doc,type_names,{"for","entity","entity_type","source_entity","target_entity"})
            doc=rewrite_references(doc,rule_names,{"rule"})
            return {**doc,"key":key}
        draft=rewrite(item["document"])
        if action=="merge": draft=merge(old.draft,draft)
        if old is not None and action in ("incoming","merge"):
            if old.kind!=about.kind:
                raise HTTPException(422,"Published interface kind cannot be changed; keep both instead")
            row=old
            row.revision+=1
            row.updated_by=principal.user_id
            row.updated_at=now()
        else:
            row=PlayInterface(ontology_id=world,key=key,kind=about.kind,draft=draft,
                              created_by=principal.user_id,updated_by=principal.user_id)
            session.add(row);session.flush()
        versions=item.get("versions")
        if versions is None: # v1 package contained a single published document.
            versions=[{"number":1,"document":item["document"]}]
            selected=1
        else:
            selected=item.get("published")
        chosen=None
        local_versions=interfaces.versions(session,row)
        by_digest={v.digest:v for v in local_versions}
        for history in sorted(versions,key=lambda v:v["number"]):
            doc=rewrite(history["document"])
            current=by_digest.get(digest(doc))
            if current is None:
                row.draft=doc
                problems,types,refs=interfaces.check(interfaces.World(session,world),doc)
                errors=[p for p in problems if p["level"]=="error"]
                if errors and history["number"]==selected:
                    raise HTTPException(422,{"message":"Imported interface cannot be published","errors":errors})
                if errors:
                    # Historical documents can refer to retired definitions.
                    # Retain them as history, never activate invalid references.
                    number=max([v.number for v in local_versions]+[0])+1
                    current=PlayInterfaceVersion(interface_id=row.id,number=number,document=doc,entity_ids=types,
                        resolved_refs={"refs":refs},digest=digest(doc),published_by=principal.user_id,published_at=now())
                    session.add(current);session.flush()
                else:
                    current=interfaces._publish(session,interfaces.World(session,world),row,principal.user_id)
                local_versions.append(current);by_digest[current.digest]=current
            if history["number"]==selected:
                chosen=current
        row.draft=draft
        if action=="merge" and old.published_version_id:
            # Merge the draft, keep existing publication until explicitly published.
            pass
        elif chosen:
            row.published_version_id=chosen.id
            row.is_default=bool(item["is_default"] and not interfaces._has_default(session,row,chosen.entity_ids))
        elif action=="incoming":
            row.published_version_id=None
            row.is_default=False
        if action!="merge":
            row.enabled=item.get("enabled",True)
        session.flush()
    return records
