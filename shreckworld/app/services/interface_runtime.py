"""Run generic published interfaces using existing Ledger and Game Rule authority.

Instances are private by default. Shareable GM runs can be opened by table participants
with a personal Ledger in the roster. Every action is checked again.
"""
from functools import partial
from hashlib import sha256

from fastapi import HTTPException
from sqlalchemy import or_, select, update

from app.integrations import knowledge_graph
from app.models.play_interfaces import PlayInterfaceInstance, PlayInterfaceVersion
from app.models.shrecktables import Table
from app.schemas.game_rules import LiveRunCreate
from app.schemas.interface_runtime import Action, GenericBody, Invoke, Launch, Move
from app.services import game_play, game_rules, interface_documents, ledger_assignments, play_interfaces, play_table


def authority(session, world, principal, side, table_id):
    table = session.get(Table, table_id) if table_id is not None else None
    if table_id is not None and (table is None or table.ontology_id != world.active_ontology_id or table.world_id != world.id or table.status != "active"):
        raise HTTPException(404, "Table not found in this world")
    if side == "gm":
        if table is None:
            if principal.role != "admin":
                raise HTTPException(403, "Choose a table you manage")
        elif principal.role != "admin" and not any(member.user_id == principal.user_id and (member.role == "gm" or play_table.game_master_of(session, table.id) == principal.user_id) for member in table.memberships):
            raise HTTPException(403, "Only the GM of this table can launch this interface")
    elif table is not None and not any(member.user_id == principal.user_id for member in table.memberships):
        raise HTTPException(403, "You are not a member of this table")
    return table


def _reader(session, principal, table):
    led = play_table.led_by(session, table.id, principal.user_id) if table else {}
    return partial(knowledge_graph.read_object, **led), led


def _objects(session, world, principal, side, table, participants, token):
    read, _ = _reader(session, principal, table)
    personal = {item["object_id"] for item in ledger_assignments.access(session, world.active_ontology_id, principal)["assignments"]}
    objects = {}
    for ids in participants.values():
        for ident in ids:
            if ident in objects:
                continue
            obj = read(world.active_ontology_id, ident, token)
            if obj.ontology_id != world.active_ontology_id or obj.id != ident:
                raise HTTPException(404, "Ledger is not in this world")
            if side == "user" and str(obj.owner_id) != principal.user_id and ident not in personal:
                raise HTTPException(403, "Choose a Ledger owned by or assigned to you")
            objects[ident] = obj
    return objects


def _body(session, world, version):
    blueprint = game_rules.world_blueprint(session, world.active_ontology_id)
    body = interface_documents.current(version.document["body"], version.resolved_refs["refs"], blueprint,
                                       lambda: interface_documents.rule_names(session, world.active_ontology_id))
    return GenericBody.model_validate(body), blueprint


def catalog(session, world, principal, token, object_id=None, table_id=None):
    if interface_documents.source_of(session, world.active_ontology_id) == interface_documents.BLUEPRINT:
        return []
    side = "user" if object_id else "gm"
    table = authority(session, world, principal, side, table_id)
    obj = _objects(session, world, principal, side, table, {"ledger": [object_id]}, token)[object_id] if object_id else None
    blueprint = game_rules.world_blueprint(session, world.active_ontology_id)
    result = []
    for row, version in play_interfaces._rows(session, world.active_ontology_id):
        if not version or not row.enabled or row.kind != "generic" or version.document.get("type", "user") != side:
            continue
        if obj and not set(blueprint.lineage(obj.entity_id)).intersection(version.entity_ids):
            continue
        body, _ = _body(session, world, version)
        result.append({"id": row.id, "version_id": version.id, "title": version.document["title"],
                       "description": version.document.get("description", ""), "type": side,
                       "body": body.model_dump(by_alias=True)})
    return result


def launch(session, world, principal, token, payload: Launch):
    options = catalog(session, world, principal, token, payload.object_id, payload.table_id)
    option = next((item for item in options if item["id"] == payload.interface_id and item["version_id"] == payload.version_id), None)
    if option is None:
        raise HTTPException(409, "Interface is no longer available; reload")
    version = session.get(PlayInterfaceVersion, option["version_id"])
    body, blueprint = _body(session, world, version)
    table = authority(session, world, principal, option["type"], payload.table_id)
    if payload.shared and (option["type"] != "gm" or not body.shareable or table is None):
        raise HTTPException(422, "This interface cannot be shared at a table")
    participants = dict(payload.participants)
    if set(participants) - {role.key for role in body.participants}:
        raise HTTPException(422, "Unknown participant role")
    for role in body.participants:
        ids = participants.setdefault(role.key, [])
        if not role.min <= len(ids) <= role.max or len(set(ids)) != len(ids):
            raise HTTPException(422, f"Invalid participant count for {role.label}")
    if payload.object_id:
        participants["ledger"] = [payload.object_id]
    objects = _objects(session, world, principal, option["type"], table, participants, token)
    for role in body.participants:
        accepted = {ident for ident, entity in blueprint.entities.items() if any(interface_documents.same_name(entity["name"], name) for name in role.for_)}
        for ident in participants[role.key]:
            if role.for_ and not accepted.intersection(blueprint.lineage(objects[ident].entity_id)):
                raise HTTPException(422, f"Incompatible Ledger for {role.label}")
    ruleset, _, _ = game_rules.active_version(session, world)
    instance = PlayInterfaceInstance(world_id=world.id, ontology_id=world.active_ontology_id, version_id=version.id,
                                     actor_id=principal.user_id, table_id=payload.table_id, participants=participants, shared=payload.shared,
                                     ruleset_version_id=ruleset.id if ruleset else None)
    session.add(instance)
    session.commit()
    return state(session, world, principal, token, instance.id)


def _personal_ids(session, world, principal, objects):
    assigned = {item["object_id"] for item in ledger_assignments.access(session, world.active_ontology_id, principal)["assignments"]}
    return {ident for ident, obj in objects.items() if str(obj.owner_id) == principal.user_id or ident in assigned}


def _context(session, world, principal, token, ident):
    row = session.get(PlayInterfaceInstance, ident)
    if row is None or row.world_id != world.id or row.ontology_id != world.active_ontology_id:
        raise HTTPException(404, "Interface instance not found")
    launcher = row.actor_id == principal.user_id
    if not launcher and not (row.shared and row.table_id is not None):
        raise HTTPException(404, "Interface instance not found")
    version = session.get(PlayInterfaceVersion, row.version_id)
    side = version.document.get("type", "user")
    table = authority(session, world, principal, side if launcher else "user", row.table_id)
    if launcher:
        objects = _objects(session, world, principal, side, table, row.participants, token)
    else:
        # A shared run does not grant visibility. Hide inaccessible records (including their ids).
        objects = {}
        for object_id in {ident for ids in row.participants.values() for ident in ids}:
            try:
                objects.update(_objects(session, world, principal, "gm", None, {"record": [object_id]}, token))
            except HTTPException as error:
                if error.status_code not in {403, 404}:
                    raise
    personal = _personal_ids(session, world, principal, objects)
    if not launcher and not personal:
        raise HTTPException(404, "Interface instance not found")
    body, blueprint = _body(session, world, version)
    return row, version, table, objects, body, blueprint, launcher, personal


def _entry_for(version, page, action, entries):
    # Resolve the authored rule by its published reference, not a client-supplied rule id.
    refs = [ref for ref in version.resolved_refs["refs"] if ref["kind"] == "rule"
            and ref["path"][:2] == ["pages", page]
            and version.document["body"]["pages"][page]["components"][ref["path"][3]].get("key") == action.key]
    ids = {rule for ref in refs for rule in ref["ids"]}
    return next((item for item in entries if game_rules.entry_rule_data(item)["id"] in ids), None)


def state(session, world, principal, token, ident):
    row, version, _, objects, body, blueprint, launcher, personal = _context(session, world, principal, token, ident)
    active, entries, _ = game_rules.active_version(session, world)
    actions, definitions = {}, {}
    if active and active.id == row.ruleset_version_id:
        for component in body.pages[row.page].components:
            if isinstance(component, Action) and (launcher or component.actor == "participant"):
                entry = _entry_for(version, row.page, component, entries)
                if entry:
                    actions[component.key] = entry["document"]["inputs"]
                    definitions[component.key] = entry["definition_id"]
    return {"id": row.id, "title": version.document["title"], "interface_id": version.interface_id, "action_inputs": actions, "action_definitions": definitions,
            "revision": row.revision, "page": row.page, "finished": row.finished, "can_advance": launcher, "shared": row.shared,
            "personal_ids": sorted(personal), "body": body.model_dump(by_alias=True),
            "participants": {role: [ident for ident in ids if ident in objects] for role, ids in row.participants.items()},
            "records": {ident: {"id": obj.id, "alias": obj.alias, "entity_name": obj.entity_name,
                                "values": {prop["name"]: obj.values.get(pid, {}) for pid, prop in blueprint.sheet_properties(obj.entity_id)}}
                        for ident, obj in objects.items()}}


def instances(session, world, principal, token, object_id=None, table_id=None):
    rows = session.scalars(select(PlayInterfaceInstance).where(
        PlayInterfaceInstance.world_id == world.id, PlayInterfaceInstance.ontology_id == world.active_ontology_id,
        or_(PlayInterfaceInstance.actor_id == principal.user_id, PlayInterfaceInstance.shared.is_(True)), PlayInterfaceInstance.finished.is_(False),
        PlayInterfaceInstance.table_id == table_id).order_by(PlayInterfaceInstance.created_at.desc()))
    result = []
    for row in rows:
        if row.actor_id == principal.user_id:
            if row.participants.get("ledger", []) != ([object_id] if object_id else []):
                continue
        elif not object_id or object_id not in {ident for ids in row.participants.values() for ident in ids}:
            continue
        try:
            item = state(session, world, principal, token, row.id)
        except HTTPException as error:
            if error.status_code in {403, 404}:
                continue
            raise
        if row.actor_id != principal.user_id and object_id not in item["personal_ids"]:
            continue
        result.append(item)
    return result


def move(session, world, principal, token, ident, payload: Move, finish=False):
    row, _, _, _, body, _, launcher, _ = _context(session, world, principal, token, ident)
    if not launcher:
        raise HTTPException(403, "Only the launcher can advance or finish this interface")
    if row.finished or payload.page >= len(body.pages):
        raise HTTPException(409, "Interface is finished or page does not exist")
    changed = session.execute(update(PlayInterfaceInstance).where(
        PlayInterfaceInstance.id == row.id, PlayInterfaceInstance.revision == payload.expected_revision,
        PlayInterfaceInstance.finished.is_(False)).values(page=payload.page, finished=finish, revision=PlayInterfaceInstance.revision + 1))
    if changed.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "Interface changed; reload")
    session.commit()
    return state(session, world, principal, token, ident)


def invoke(session, world, principal, token, ident, payload: Invoke):
    row, version, table, objects, body, _, launcher, personal = _context(session, world, principal, token, ident)
    if row.finished or row.revision != payload.expected_revision:
        raise HTTPException(409, "Interface is finished or changed; reload")
    action = next((c for c in body.pages[row.page].components if isinstance(c, Action) and c.key == payload.action), None)
    if action is None:
        raise HTTPException(422, "Action is not on the current page")
    if not launcher and action.actor != "participant":
        raise HTTPException(403, "Only the launcher may invoke this action")
    active, entries, _ = game_rules.active_version(session, world)
    if active is None or active.id != row.ruleset_version_id:
        raise HTTPException(409, "Ruleset changed; start a new interface")
    entry = _entry_for(version, row.page, action, entries)
    if entry is None:
        raise HTTPException(409, "The interface rule is not published in the active ruleset")
    inputs = dict(payload.inputs)
    for spec in entry["document"]["inputs"]:
        key, kind = spec["key"], spec["kind"]
        if kind in {"object", "linked"}:
            role = action.bindings.get(key)
            allowed = [ident for ident in row.participants.get(role, []) if ident in objects]
            if key not in inputs and len(allowed) == 1:
                inputs[key] = allowed[0]
            if inputs.get(key) not in allowed:
                raise HTTPException(403, f"Select a participant for {key}")
    if not launcher:
        # The primary actor must be personal even for a site GM. Only personal records
        # can receive a participant's effects; other visible records may be read.
        primary = game_rules.primary_key(entry["document"])
        targets = game_play.engine.effect_targets(entry["document"], game_rules.version_loader(entries))
        if inputs.get(primary) not in personal or any(inputs.get(key) not in personal for key in targets):
            raise HTTPException(403, "Participant actions may only act for or change your own Ledgers")
    read, led = _reader(session, principal, table)
    execution, _ = game_play.live_run(session, world, entry["definition_id"],
        LiveRunCreate.model_validate({"inputs": inputs, "version_id": active.id, "table_id": row.table_id,
                                     "idempotency_key": sha256(f"{row.id}:{principal.user_id}:{payload.action}:{payload.request_id}".encode()).hexdigest()}),
        principal, token, read, write_object=partial(knowledge_graph.write_values, **led),
        change_objects=partial(knowledge_graph.change_batch, **led), leads=bool(led))
    if table:
        play_table.log_run(session, table, execution)
    return game_rules.record_for(execution, principal)
