"""Game Engine rules API: authoring, rule packs (export/import), input options, sandbox runs, the
execution log, rule entries of ruleset drafts and the rules that count in a world.

Transport only; business rules live in `app.services.game_rules` and `app.services.game_rule_packs`. Contract:
Documentation/Architecture/GAME_ENGINE_RULES.md.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.db.session import get_db
from app.integrations import knowledge_graph
from app.integrations.ontologies import resolve_ontology
from app.integrations.worlds import resolve_world
from app.schemas.game_rules import (
    ActiveRulesRead, ExecutionPage, ExecutionRead, InputOptionsCreate, InputOptionsRead, RuleEntryCreate,
    RulePackExport, RulePackImportRead, RuleRead, RuleTemplate,
    RuleUpdate, RuleWrite, SandboxRunCreate, WorldRulesetRead,
)
from app.services import game_rule_packs
from app.services import game_rules as service
from app.services.game_rule_engine import TEMPLATES

router = APIRouter(prefix="/api/v1/game-engine", tags=["ShreckWorld game engine rules"])


def require_rule_author(principal: ShrecknetPrincipal = Depends(get_current_user)) -> ShrecknetPrincipal:
    if principal.role not in service.AUTHOR_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator, World Builder or Game Master privileges required")
    return principal


def authorized_world(ontology_id: int, token: str = Depends(oauth2_scheme),
                     _: ShrecknetPrincipal = Depends(require_rule_author)) -> int:
    """Resolve the world through Shrecknet with the caller's token (role checked first)."""
    resolve_ontology(ontology_id, token)
    return ontology_id


def _read(session: Session, ontology_id: int, rule, principal: ShrecknetPrincipal) -> RuleRead:
    return service.rule_read(rule, principal, service.world_blueprint(session, ontology_id),
                             service.rule_loader(session, ontology_id))


def read_kg_object(ontology_id: int, object_id: str, token: str, **table: int):
    # Looked up at call time so tests can replace the integration. `table`: `table_id`, see `play_table.led_by`.
    return knowledge_graph.read_object(ontology_id, object_id, token, **table)


@router.get("/rule-templates", response_model=list[RuleTemplate])
def rule_templates(_: ShrecknetPrincipal = Depends(require_rule_author)):
    return TEMPLATES


@router.get("/ontologies/{ontology_id}/rules", response_model=list[RuleRead])
def list_rules(ontology_id: int = Depends(authorized_world),
               principal: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    blueprint = service.world_blueprint(session, ontology_id)
    load_rule = service.rule_loader(session, ontology_id)
    return [service.rule_read(rule, principal, blueprint, load_rule) for rule in service.list_rules(session, ontology_id)]


@router.post("/ontologies/{ontology_id}/rules", response_model=RuleRead, status_code=status.HTTP_201_CREATED)
def create_rule(payload: RuleWrite, ontology_id: int = Depends(authorized_world),
                principal: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    rule = service.create_rule(session, ontology_id, payload, principal)
    return _read(session, ontology_id, rule, principal)


@router.get("/ontologies/{ontology_id}/rules/{rule_id}", response_model=RuleRead)
def get_rule(rule_id: str, ontology_id: int = Depends(authorized_world),
             principal: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    rule = service.get_rule(session, ontology_id, rule_id)
    return _read(session, ontology_id, rule, principal)


@router.put("/ontologies/{ontology_id}/rules/{rule_id}", response_model=RuleRead)
def update_rule(rule_id: str, payload: RuleUpdate, ontology_id: int = Depends(authorized_world),
                principal: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    rule = service.update_rule(session, ontology_id, rule_id, payload, principal)
    return _read(session, ontology_id, rule, principal)


@router.delete("/ontologies/{ontology_id}/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_rule(rule_id: str, ontology_id: int = Depends(authorized_world),
                principal: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    service.delete_rule(session, ontology_id, rule_id, principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/ontologies/{ontology_id}/rule-packs/export")
def export_rule_pack(payload: RulePackExport, ontology_id: int, token: str = Depends(oauth2_scheme),
                     _: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    """Download the chosen rules and every rule they call as a `shreck-rule-pack/1` JSON file."""
    world = resolve_ontology(ontology_id, token)
    data, filename = game_rule_packs.export_pack(session, ontology_id, payload.rule_ids, world.name)
    return Response(data, media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.post("/ontologies/{ontology_id}/rule-packs/import", response_model=RulePackImportRead)
def import_rule_pack(file: UploadFile = File(...), dry_run: bool = Form(False),
                     ontology_id: int = Depends(authorized_world),
                     principal: ShrecknetPrincipal = Depends(require_rule_author), session: Session = Depends(get_db)):
    """Create the pack's rules this world lacks (by name, never overwriting); `dry_run` only reports."""
    pack = game_rule_packs.read_pack(file.file.read(game_rule_packs.MAX_PACK_BYTES + 1))
    return game_rule_packs.import_pack(session, ontology_id, pack, principal, dry_run)


@router.get("/ontologies/{ontology_id}/rules/{rule_id}/input-options", response_model=InputOptionsRead)
def input_options(rule_id: str, object_id: str = Query(min_length=1, max_length=64),
                  ontology_id: int = Depends(authorized_world), token: str = Depends(oauth2_scheme),
                  session: Session = Depends(get_db)):
    """Legacy form: `object_id` fills every object input."""
    rule = service.get_rule(session, ontology_id, rule_id)
    return service.input_options_for_object(session, ontology_id, rule, object_id, token, read_kg_object)


@router.post("/ontologies/{ontology_id}/rules/{rule_id}/input-options", response_model=InputOptionsRead)
def input_options_for(rule_id: str, payload: InputOptionsCreate, ontology_id: int = Depends(authorized_world),
                      token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    """The objects chosen so far (object inputs, optionally linked inputs) -> every choice left."""
    rule = service.get_rule(session, ontology_id, rule_id)
    return service.input_options(session, ontology_id, service.runnable_document(rule), payload.inputs, token,
                                 read_kg_object)


@router.post("/ontologies/{ontology_id}/rules/{rule_id}/sandbox-runs", response_model=ExecutionRead,
             status_code=status.HTTP_201_CREATED)
def sandbox_run(rule_id: str, payload: SandboxRunCreate, ontology_id: int = Depends(authorized_world),
                token: str = Depends(oauth2_scheme), principal: ShrecknetPrincipal = Depends(require_rule_author),
                session: Session = Depends(get_db)):
    return service.sandbox_run(session, ontology_id, rule_id, payload, principal, token, read_kg_object)


@router.get("/ontologies/{ontology_id}/executions", response_model=ExecutionPage)
def list_executions(ontology_id: int = Depends(authorized_world),
                    rule_id: str | None = Query(default=None, max_length=36),
                    object_id: str | None = Query(default=None, max_length=64),
                    mode: Literal["test", "live"] | None = None,
                    limit: int = Query(default=25, ge=1, le=100), cursor: str | None = Query(default=None, max_length=200),
                    principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    rows, next_cursor = service.list_executions(session, ontology_id, rule_id=rule_id, object_id=object_id,
                                                mode=mode, limit=limit, cursor=cursor, viewer=principal)
    return {"items": [service.record_for(row, principal) for row in rows], "next_cursor": next_cursor}


@router.get("/ontologies/{ontology_id}/rulesets", response_model=list[WorldRulesetRead])
def world_rulesets(ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db)):
    return service.world_rulesets(session, ontology_id)


@router.post("/ontologies/{ontology_id}/rules/{rule_id}/ruleset-entries", response_model=WorldRulesetRead,
             status_code=status.HTTP_201_CREATED)
def add_rule_entry(rule_id: str, payload: RuleEntryCreate, ontology_id: int = Depends(authorized_world),
                   session: Session = Depends(get_db)):
    return service.add_rule_entry(session, ontology_id, rule_id, payload.ruleset_id, payload.expected_revision)


@router.delete("/ontologies/{ontology_id}/rulesets/{ruleset_id}/entries/{definition_id}",
               status_code=status.HTTP_204_NO_CONTENT)
def remove_rule_entry(ruleset_id: str, definition_id: str, ontology_id: int = Depends(authorized_world),
                      session: Session = Depends(get_db)):
    service.remove_rule_entry(session, ontology_id, ruleset_id, definition_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/worlds/{world_id}/active-rules", response_model=ActiveRulesRead)
def active_rules(world_id: str, token: str = Depends(oauth2_scheme),
                 _: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    """Any signed-in member who can open the world reads which rules count in it."""
    return service.active_rules(session, resolve_world(world_id, token))
