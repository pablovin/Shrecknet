"""Portable graph selection and authenticated service bridge."""
import base64

from fastapi import HTTPException
from app.integrations.knowledge_graph import _send, ObjectWriteError
from app.services import content_archive as archive


def inventory(part):
    return [{"id": "ledger:"+r["ref"], "label": r["alias"]} for r in part.get("objects", [])] + [
        {"id":r["kind"]+":"+r["id"], "label":r.get("name") or r["id"]} for r in part.get("events", [])]


def _request(world, method, endpoint, token, body=None):
    try:
        # Catalog uses POST as well, to avoid a GET request body.
        return _send(method, f"/knowledge-graph/ontologies/{world}/content-package/{endpoint}", token, body or {}, 240)
    except ObjectWriteError as exc:
        raise HTTPException(exc.status or 503, str(exc)) from exc


def catalog(world, token):
    return _request(world, "POST", "catalog", token)


def export(world, token, selected, assets):
    raw = _request(world, "POST", "export", token, {"selected": selected})
    for key, encoded in raw["assets"].items():
        if archive.add_asset(assets, base64.b64decode(encoded, validate=True)) != key:
            raise ValueError("Invalid Ledger media digest")
    return raw["part"]


def referenced_assets(value):
    if isinstance(value, str) and value.startswith("asset:"):
        yield value[6:]
    elif isinstance(value, dict):
        for v in value.values():
            yield from referenced_assets(v)
    elif isinstance(value, list):
        for v in value:
            yield from referenced_assets(v)


def validate(part, assets):
    if not isinstance(part, dict) or set(part) != {"objects","events","links","narrative","chronology"}:
        raise ValueError("Invalid Ledger package")
    ids = [r["ref"] for r in part["objects"]] + [r["id"] for r in part["events"]]
    if len(ids) != len(set(ids)) or len(ids) > 20000:
        raise ValueError("Duplicate or excessive Ledger records")
    if set(referenced_assets(part)) - assets.keys():
        raise ValueError("Missing Ledger media")
    select_part(part, [r["id"] for r in inventory(part)])


def apply(world, token, part, assets, decisions, source_mapping, source_revisions, **options):
    keys = set(referenced_assets(part))
    return _request(world, "POST", "import", token, {
        "part":part,"decisions":decisions,"source_mapping":source_mapping,"source_revisions":source_revisions,
        "assets":{k:base64.b64encode(assets[k]).decode() for k in keys},**options})


def select_part(part, selected):
    keys = set(selected)
    known = {"ledger:"+r["ref"] for r in part["objects"]} | {r["kind"]+":"+r["id"] for r in part["events"]}
    if keys-known:
        raise ValueError("Unknown selected Ledger records")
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
        raise ValueError("Missing Ledger dependency")
    return {"objects":[r for r in part["objects"] if r["ref"] in objects],
            "events":[r for r in part["events"] if r["id"] in events],
            "links":[r for r in part["links"] if r["source"] in objects and r["target"] in objects],
            "narrative":[r for r in part["narrative"] if r["ledger"] in objects and r["event"] in events],
            "chronology":[r for r in part["chronology"] if r["source"] in events and r["target"] in events]}

