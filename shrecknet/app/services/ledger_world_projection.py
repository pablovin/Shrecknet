"""Pure graph assembly, keeping identity namespaces disjoint and edges closed."""
from app.schemas.ledger_world import LedgerWorldGraph, WorldNode, WorldEdge

def world_graph(world, objects, links, event_links, truncated=False):
    nodes = {}
    edges = {}
    def node(kind, ident, name, page_id=None, **data):
        key = f"{'ledger' if kind == 'entity' else kind}:{ident}"
        nodes.setdefault(key, WorldNode(id=key, kind=kind, name=name or ident, page_id=page_id or ident, **data))
        return key
    def edge(source, target, label):
        if source in nodes and target in nodes:
            edges.setdefault((source,target,label), WorldEdge(source=source,target=target,label=label))
    for obj in objects:
        node("entity", obj["id"], obj["alias"], entity_id=obj["entity_id"],
             image_url=obj.get("image_url"), description=obj.get("description") or "")
    for link in links:
        edge(f"ledger:{link['source']}",f"ledger:{link['target']}",link["label"] or "related to")
    for row in event_links:
        target = f"ledger:{row['object_id']}"
        if target not in nodes:
            continue
        scene = node("scene",row["scene_id"],row["scene_name"], source_id=row.get("scene_source"))
        event = scene
        if row["kind"] == "milestone":
            event = node("milestone",row["event_id"],row["name"],page_id=row["scene_id"],source_id=row.get("source_id"))
            edge(scene,event,"contains")
        edge(event,target,row["label"] or "related to")
    return LedgerWorldGraph(ontology_id=world,nodes=list(nodes.values()),edges=list(edges.values()),truncated=truncated)
