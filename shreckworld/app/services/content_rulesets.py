"""Puts an imported package's rules in play: publishes its named ruleset and selects it for the world.
An export names the ruleset in play, so that its package does the same where it is imported.

A sheet rolls only the rules of the version its world selected, so stored rules alone give no dice.
Everything runs in the import's transaction: nothing here commits, and a preview rolls it back.
"""
from fastapi import HTTPException
from sqlalchemy import select

from app.models.game_engine import GameBinding, GameDefinition, GameRuleset, GameRulesetVersion
from app.schemas.game_engine import BindingCreate, RulesetCreate
from app.services import game_engine as registry, game_rule_engine as engine, game_rules
from app.services.migration_center import world_directory
from app.services.world_rules import read_world_rules, select_world_rules

DECISION = "ruleset"


def worlds_of(ontology_id, token):
    """The worlds that play this ontology; none without a token (the SQL-only callers)."""
    if not token:
        return []
    return [{"id": row["id"], "name": row["name"]} for row in world_directory(token)
            if row["active_ontology_id"] == ontology_id]


def state(session, ontology_id, worlds):
    """What the preview's fingerprint must notice: bound rulesets and each world's selection."""
    return {"rulesets": sorted((row.id, row.name, row.status, row.definition_revision) for row in _bound(session, ontology_id)),
            "worlds": [(world["id"], read_world_rules(session, world["id"]).model_dump()) for world in worlds]}


def _bound(session, ontology_id):
    return list(session.scalars(select(GameRuleset).join(GameBinding, GameBinding.ruleset_id == GameRuleset.id)
                                .where(GameBinding.ontology_id == ontology_id).order_by(GameRuleset.created_at, GameRuleset.id)))


def _latest(session, ruleset):
    return session.scalar(select(GameRulesetVersion).where(GameRulesetVersion.ruleset_id == ruleset.id)
                          .order_by(GameRulesetVersion.definition_revision.desc()).limit(1))


def _with_called(session, ontology_id, names):
    """The world's rules of these names and every rule they call, which must be in the same version."""
    rows = game_rules.list_rules(session, ontology_id)
    by_id = {row.id: row for row in rows}
    pending = [row for row in rows if row.name in names]
    found = {}
    while pending:
        row = pending.pop()
        if row.id not in found:
            found[row.id] = row
            pending += [by_id[step["rule"]] for _, step in engine.call_steps(row.document) if step["rule"] in by_id]
    return sorted(found.values(), key=lambda row: row.name.casefold())


def _entries(session, ruleset):
    rows = session.scalars(select(GameDefinition).where(GameDefinition.ruleset_id == ruleset.id, GameDefinition.kind == "resolution"))
    return [(row, entry) for row in rows if (entry := game_rules.resolution_entry(row.id, row.payload)) is not None]


def _contains(session, ruleset, rules):
    held = {(entry["source"] or {}).get("rule_id"): (entry["source"] or {}).get("rule_revision") for _, entry in _entries(session, ruleset)}
    return all(held.get(rule.id) == rule.revision for rule in rules)


def exported(session, ontology_id, rule_names, token):
    """The ruleset an export names: the one in play that holds most of the exported rules, None when none does."""
    if not rule_names or not _bound(session, ontology_id):
        return None
    ids = {row.id for row in game_rules.list_rules(session, ontology_id) if row.name in rule_names}
    best, held = None, 0
    for world in worlds_of(ontology_id, token):
        selected = read_world_rules(session, world["id"]).version_id
        version = session.get(GameRulesetVersion, selected) if selected else None
        if version is None:
            continue
        entries = [game_rules.resolution_entry(str(item.get("id")), item.get("payload"))
                   for item in version.definitions_snapshot or [] if item.get("kind") == "resolution"]
        count = len(ids & {(entry["source"] or {}).get("rule_id") for entry in entries if entry})
        if count > held:
            best, held = session.get(GameRuleset, version.ruleset_id), count
    return {"name": best.name, "edition": best.edition} if best else None


def _publish(session, ontology_id, about, ruleset, rules, actor_id):
    if ruleset is None:
        ruleset = registry.create_ruleset(session, RulesetCreate(**about), actor_id, commit=False)
        registry.create_binding(session, BindingCreate(ontology_id=ontology_id, ruleset_id=ruleset.id), actor_id, commit=False)
    elif ruleset.status == "published":
        registry.reopen_ruleset(session, ruleset.id, ruleset.definition_revision, commit=False)
    elif ruleset.status == "approved":
        # An approval covers only what was reviewed; the package's rules need it again.
        ruleset.status, ruleset.approved_by, ruleset.approved_at = "draft", None, None
    previous = _latest(session, ruleset)
    # A rule that was deleted and imported again has a new id: its old entry gives way to the new one.
    wanted = {rule.name.casefold(): rule.id for rule in rules}
    for row, entry in _entries(session, ruleset):
        ident = wanted.get(entry["name"].casefold())
        if ident and (entry["source"] or {}).get("rule_id") != ident:
            session.delete(row)
    session.flush()
    for rule in rules:
        game_rules.add_rule_entry(session, ontology_id, rule.id, ruleset.id, rule.revision, commit=False)
    registry.approve_ruleset(session, ruleset.id, ruleset.definition_revision, actor_id, commit=False)
    return registry.publish_ruleset(session, ruleset.id, ruleset.definition_revision, actor_id,
                                    previous.id if previous else None, commit=False)


def apply(session, ontology_id, principal, about, rule_names, decisions, worlds):
    """Publish and select the package's ruleset. `rule_names` are the imported rules' names in the destination."""
    report = {"name": about["name"] if about else None, "edition": about["edition"] if about else None,
              "worlds": [world["name"] for world in worlds], "rules": 0, "reason": None}
    if about is None:
        return {**report, "status": "missing", "action": "keep",
                "reason": "The package names no ruleset. Its rules are stored, but not put in play."}
    choice = decisions.get(DECISION, "keep")
    if choice not in ("keep", "incoming"):
        raise HTTPException(422, "Choose to keep the rules in play or to use the package's ruleset")
    rules = _with_called(session, ontology_id, set(rule_names))
    report["rules"] = len(rules)
    ruleset = next((row for row in _bound(session, ontology_id) if row.name.casefold() == about["name"].casefold()), None)
    latest = _latest(session, ruleset) if ruleset else None
    ready = bool(latest and latest.status == "published" and ruleset.status == "published" and _contains(session, ruleset, rules))
    selections = [(world, read_world_rules(session, world["id"])) for world in worlds]
    if ready and all(now.version_id == latest.id for _, now in selections):
        return {**report, "status": "identical", "action": "keep"}
    reasons = []
    others = [world["name"] for world, now in selections if now.legacy_conflict or now.version_id and not (ready and now.version_id == latest.id)]
    if others:
        reasons.append("Another rules version is in play in " + ", ".join(others) + ".")
    if ruleset and ruleset.status != "published":
        reasons.append("This world's ruleset of the same name has unpublished changes, which would be published too.")
    if reasons and choice == "keep":
        return {**report, "status": "conflict", "action": "keep", "reason": " ".join(reasons)}
    version = latest if ready else _publish(session, ontology_id, about, ruleset, rules, principal.user_id)
    for world, now in selections:
        if now.version_id != version.id:
            select_world_rules(session, world["id"], ontology_id, version.id, now.revision, principal.user_id, commit=False)
    return {**report, "status": "conflict" if reasons else "new", "action": "incoming" if reasons else "create",
            "reason": " ".join(reasons) or None}
