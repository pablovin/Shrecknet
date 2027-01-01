"""Portable record dependencies; never rely on a package's claimed dependency graph."""
from app.services import game_rule_engine as engine
from app.services import play_interfaces
import json


def dependency_map(parts):
    bp = parts.get("blueprints", {})
    names = {row["name"].casefold():row["name"] for row in bp.get("blueprints", [])}
    rules = {row["name"].casefold():row["name"] for row in parts.get("rules", {}).get("rules", [])}
    props, semantics, relationships = {}, {}, {}
    edges = {}

    def add(source, target):
        if source != target:
            edges.setdefault(source,set()).add(target)

    def blueprint(source, value):
        if isinstance(value,str) and value.casefold() in names:
            add(source,"blueprints/"+names[value.casefold()])

    def rule(source, value):
        if isinstance(value,str) and value.casefold() in rules:
            add(source,"rules/"+rules[value.casefold()])

    for row in bp.get("blueprints",[]):
        source="blueprints/"+row["name"]
        edges.setdefault(source,set())
        blueprint(source,row.get("parent"))
        for prop in row.get("properties",[]):
            props.setdefault(prop["name"].casefold(),set()).add(source)
            if prop.get("semantic_type"):
                semantics.setdefault(prop["semantic_type"].casefold(),set()).add(source)
    for rel in bp.get("relationships",[]):
        source="blueprints/"+names[rel["source"].casefold()]
        target="blueprints/"+names[rel["target"].casefold()]
        add(source,target)
        for label in (rel["name"],rel.get("inverse_name")):
            if label:
                relationships.setdefault(label.casefold(),set()).update((source,target))

    def named(source, kind, value):
        if isinstance(value,list):
            for item in value: named(source,kind,item)
        elif isinstance(value,str):
            if kind=="rule": rule(source,value)
            elif kind=="entity": blueprint(source,value)
            else:
                index={"property":props,"semantic_type":semantics,"relationship":relationships}[kind]
                for target in index.get(value.casefold(),()):
                    add(source,target)

    def scan(source, value):
        if isinstance(value,dict):
            for key, child in value.items():
                kind={"entity":"entity","entity_type":"entity","entity_types":"entity","for":"entity",
                      "source_entity":"entity","target_entity":"entity","property":"property",
                      "semantic_type":"semantic_type","relationship":"relationship","rule":"rule"}.get(key)
                if kind: named(source,kind,child)
                scan(source,child)
        elif isinstance(value,list):
            for item in value:scan(source,item)

    for row in parts.get("rules",{}).get("rules",[]):
        source="rules/"+row["name"]
        edges.setdefault(source,set())
        scan(source,row["document"])
        for _,step in engine.call_steps(row["document"]):
            rule(source,step["rule"])
    for row in parts.get("interfaces",[]):
        source="interfaces/"+row["document"]["key"]
        edges.setdefault(source,set())
        for doc in [row["document"],*[v["document"] for v in row.get("versions",[])]]:
            about=play_interfaces.envelope(doc)
            for name in about.for_: blueprint(source,name)
            scan(source,doc)
            _,refs,_=play_interfaces._analysed(about.kind,json.dumps(about.body,ensure_ascii=False))
            for ref in refs:
                named(source,ref.kind,ref.name)
                if ref.kind=="property" and ref.about:
                    blueprint(source,ref.about)
    source_ids={}
    for category in ("narrative","books"):
        for row in parts.get(category,{}).get("sources",[]):
            source_ids[row["id"]]=category+"/source:"+row["id"]
        for row in parts.get(category,{}).get("collections",[]):
            owner=category+"/collection:"+row["id"]
            for node in row["nodes"]:
                for sid in node["source_ids"]:
                    target=category+"/source:"+sid
                    add(owner,target);add(target,owner)
    ledger=parts.get("ledgers",{})
    events={row["id"]: "ledgers/"+row["kind"]+":"+row["id"] for row in ledger.get("events",[])}
    obj=lambda ident:"ledgers/ledger:"+ident
    def connect(a,b): add(a,b);add(b,a)
    for row in ledger.get("objects",[]):
        source=obj(row["ref"])
        blueprint(source,row["entity"])
        for target in row.get("ledger_refs",[]): add(source,obj(target))
        for image in row.get("gallery",[]):
            context=image.get("context_id")
            if image.get("context_kind")=="ledger" and context: add(source,obj(context))
            elif context in events: add(source,events[context])
    for row in ledger.get("events",[]):
        source=events[row["id"]]
        if row.get("scene_id") in events: connect(source,events[row["scene_id"]])
        if row.get("source_id") in source_ids: add(source,source_ids[row["source_id"]])
        for image in row.get("gallery",[]):
            for target in image.get("ledger_ids",[]): add(source,obj(target))
            if image.get("milestone_id") in events: add(source,events[image["milestone_id"]])
    for row in ledger.get("links",[]):
        connect(obj(row["source"]),obj(row["target"]))
        named(obj(row["source"]),"relationship",row["relationship"])
    for row in ledger.get("narrative",[]): connect(obj(row["ledger"]),events[row["event"]])
    for row in ledger.get("chronology",[]): connect(events[row["source"]],events[row["target"]])
    return {key:sorted(targets) for key,targets in edges.items()}


def resolve(wanted, edges):
    pending=[kind+"/"+name for kind,names in wanted.items() for name in names]
    seen=set(pending)
    while pending:
        for target in edges.get(pending.pop(),()):
            if target not in seen:
                seen.add(target);pending.append(target)
                kind,name=target.split("/",1)
                wanted[kind].add(name)
    return wanted
