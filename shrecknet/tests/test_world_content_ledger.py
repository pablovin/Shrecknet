"""Round-trip using a real disposable Neo4j server in package CI."""
from types import SimpleNamespace
import asyncio
import base64
import hashlib
import io
import os

import pytest
from PIL import Image
from neo4j import AsyncGraphDatabase
from app.services import world_content_ledger as ledger
from app.services.knowledge_graph_service import KnowledgeGraphService
from app.services.knowledge_graph_store import KnowledgeGraphStore


def blueprint(world):
    return {"revision":1,"entities":[{"id":f"{world}-knight","name":"Knight","parent_id":None}],
            "properties":[{"id":f"{world}-glory","entity_id":f"{world}-knight","name":"Glory",
              "data_type":"integer","cardinality":"one","value_schema":{"current_value":{"type":"integer","required":True}}}],
            "relationships":[{"id":f"{world}-friend","name":"friend","source_id":f"{world}-knight",
                              "target_id":f"{world}-knight","cardinality":"many"}]}


class Media:
    def __init__(self,path): self.base_path=path
    def _build_url(self,path): return "https://local.test/media/"+path.as_posix()
    def _decode(self,raw):
        with Image.open(io.BytesIO(raw)) as image: return image.copy()


def test_graph_package_roundtrip_and_receipt(tmp_path):
    uri=os.getenv("CONTENT_PACKAGE_NEO4J")
    if not uri: pytest.skip("Disposable Neo4j server not configured")
    async def test():
        async with AsyncGraphDatabase.driver(uri,auth=("neo4j","package-test-password")) as driver:
            async with driver.session() as graph:
                async def load(world,token,retired): return blueprint(world)
                async def exists(*args): return object()
                kg=KnowledgeGraphService(SimpleNamespace(get=exists),KnowledgeGraphStore(graph),blueprint_loader=load)
                actor=SimpleNamespace(id=1,role="admin")
                media=Media(tmp_path)
                picture=io.BytesIO()
                Image.new("RGB",(2,2),(220,50,20)).save(picture,"WEBP")
                binary=picture.getvalue()
                sha=hashlib.sha256(binary).hexdigest()
                asset="asset:"+sha
                obj=lambda ref,name,private: {"ref":ref,"entity":"Knight","alias":name,"text":"Lore","gm_only":private,
                  "node_avatar_url":asset,"values":{"Glory":{"current_value":5}},"gallery":[]}
                scene={"id":"scene-old","kind":"scene","scene_id":"scene-old","name":"Opening","description":"An event",
                    "source_id":"src-old","source_section_id":"section-old","source_markdown_asset_id":None,"gm_only":True,
                    "gallery":[{"id":"image-old","caption":"Scene","gm_only":True,"ledger_ids":["a"],"milestone_id":"m",
                                "created_at":"2026-01-01T00:00:00Z","asset":asset}],"cover_id":"image-old"}
                milestone={"id":"m","kind":"milestone","scene_id":"scene-old","name":"Moment","description":"A milestone",
                    "source_id":"src-old","source_section_id":"section-old","source_markdown_asset_id":None,"gm_only":True,
                    "temporal_type":"other","boundary_type":"none","gallery":[],"cover_id":None}
                part={"objects":[obj("a","Arthur",True),obj("b","Lancelot",False)],"events":[scene,milestone],
                      "links":[{"source":"a","target":"b","relationship":"friend"}],
                      "narrative":[{"event":"m","ledger":"a","label":"appears","manual":True,"suppressed":False}],
                      "chronology":[]}
                assets={sha:base64.b64encode(binary).decode()}
                options={"part":part,"decisions":{},"assets":assets,"source_mapping":{"src-old":"src-new","section-old":"section-new"},
                         "source_revisions":{"src-new":1}}
                preview=await ledger.apply(kg,8,actor,"token",media,{**options,"preview":True,"blueprint":blueprint(8)})
                assert await ledger.catalog(kg,8,actor)==[]
                result=await ledger.apply(kg,8,actor,"token",media,{**options,"preview":False,"state":preview["state"],"job_id":"test-job"})
                assert len(result["records"])==4
                again=await ledger.apply(kg,8,actor,"token",media,{**options,"preview":False,"state":preview["state"],"job_id":"test-job"})
                assert again==result
                entries=await ledger.catalog(kg,8,actor)
                assert len(entries)==4
                exported=await ledger.export(kg,8,actor,"token",media,[row["id"] for row in entries])
                assert len(exported["part"]["objects"])==2 and len(exported["part"]["events"])==2
                assert len(exported["part"]["links"])==1 and exported["assets"]
                assert all(row["entity"]=="Knight" and row["values"]["Glory"]["current_value"]==5 for row in exported["part"]["objects"])
                assert all(row["ref"] not in ("a","b") for row in exported["part"]["objects"])
                assert all(row["source_id"]=="src-new" for row in exported["part"]["events"])
                with pytest.raises(Exception):
                    await ledger.catalog(kg,8,SimpleNamespace(id=2,role="player"))
    asyncio.run(test())
