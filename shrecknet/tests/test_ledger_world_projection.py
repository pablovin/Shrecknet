"""Pure projection invariants, independent of Neo4j and HTTP."""
from app.services.ledger_world_projection import world_graph

def test_namespaces_deduplicate_and_preserve_milestone_parent():
    objects=[{"id":"same","entity_id":"knight","alias":"Sir Knight","image_url":"/image.png"},
             {"id":"city","entity_id":"location","alias":"City"}]
    links=[{"source":"same","target":"city","label":"visited"},
           {"source":"same","target":"secret","label":"hidden"}]
    event={"kind":"milestone","scene_id":"same","event_id":"same","scene_name":"The hunt",
           "name":"The victory","object_id":"same","label":"participated","source_id":"story"}
    result=world_graph(1,objects,links,[event,event,{**event,"object_id":"secret"}],True)
    assert {node.id for node in result.nodes}=={"ledger:same","ledger:city","scene:same","milestone:same"}
    assert len(result.edges)==3
    assert result.truncated
    milestone=next(node for node in result.nodes if node.kind=="milestone")
    assert milestone.page_id=="same" and milestone.source_id=="story"
    assert all(edge.source in {n.id for n in result.nodes} and edge.target in {n.id for n in result.nodes} for edge in result.edges)

def test_isolated_ledger_is_not_dropped():
    graph=world_graph(3,[{"id":"one","entity_id":"item","alias":"Sword"}],[],[])
    assert graph.nodes[0].id=="ledger:one"
    assert graph.edges==[] and not graph.truncated
