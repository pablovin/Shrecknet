import asyncio
import os
from importlib import import_module

from shrecknet_client import Shrecknet

ensure_user_and_login = import_module("python_sdk.examples.01_login_and_user_creation.00_user_registration").ensure_user_and_login


# Purpose:
# - Create a Knowledge Graph object (for example a Pendragon Player Knight) from an
#   Ontology Studio blueprint, edit one value, read drift warnings, then delete it.
# Requirements:
# - The world has at least one blueprint entity type. Set SHRECKNET_KG_ENTITY_NAME
#   to pick one by name (default: the first entity type).
# Expected result:
# - Prints the created object, its values after the edit, and any drift warnings.
async def main() -> None:
    base_url = os.getenv("SHRECKNET_BASE_URL", "http://localhost:8100")
    shreckworld_url = os.getenv("SHRECKWORLD_BASE_URL", "http://localhost:8121")
    ontology_id = int(os.getenv("SHRECKNET_ONTOLOGY_ID", "1"))
    wanted = os.getenv("SHRECKNET_KG_ENTITY_NAME")

    async with Shrecknet(base_url=base_url, shreckworld_base_url=shreckworld_url) as sdk:
        await ensure_user_and_login(sdk)

        # Blueprints live in ShreckWorld; values are keyed by stable property ids.
        blueprint = await sdk.shreckworld.blueprint(ontology_id)
        entities = [e for e in blueprint["entities"] if not wanted or e["name"] == wanted]
        if not entities:
            print("No matching blueprint entity type; build one in Ontology Studio first.")
            return
        entity = entities[0]
        props = [p for p in blueprint["properties"] if p["entity_id"] == entity["id"]]
        integer = next((p for p in props if p["data_type"] == "integer"), None)
        values = {integer["id"]: {"current_value": 10}} if integer else {}

        created = await sdk.knowledge_graph.create(
            ontology_id, entity_id=entity["id"], alias="Sir Example", text="Created by the SDK example.",
            values=values)
        print("created:", created.id, created.entity_name, "revision", created.revision)

        if integer:
            updated = await sdk.knowledge_graph.update(
                ontology_id, created.id, expected_revision=created.revision,
                values={integer["id"]: {"current_value": 11}})
            print("values:", updated.values)

        current = await sdk.knowledge_graph.get(ontology_id, created.id)
        for warning in current.drift:
            print("drift:", warning.code, warning.name)

        page = await sdk.knowledge_graph.list(ontology_id, entity_id=entity["id"], search="example")
        print("listed:", page.total)
        await sdk.knowledge_graph.delete(ontology_id, created.id)


if __name__ == "__main__":
    asyncio.run(main())
