#!/usr/bin/env python3
"""Puts a game system into one of your worlds: its blueprints, its rules in play, its play interfaces, and its example characters.

    python scripts/install_game_system.py <package folder> [--world NAME] [--yes]

Needs Python 3.10+ and nothing else, an administrator account, and running Shrecknet and ShreckWorld. A package is a folder:

    system.json            {"format": "shreck-game-system/2", "name": "Rust and Rain", "edition": "1", "ruleset"?: "...",
                            "default_interfaces"?: ["drifter-sheet"]}
    blueprints.zip         a blueprint bundle (or blueprints.json, the same as one document)
    rules.json             a rule pack (optional)
    play-interfaces/*.json sheets, guided steps and the other documents people open, one `shreck-interface/1` each (optional)
    characters/*.json      exported Knowledge Graph objects, one main object each (optional)

A package of format shreck-game-system/1 has these documents in its blueprints instead. It can still be installed.

Everything is matched by name. What the world lacks is added; before anything that the world already has is replaced the script asks
(--yes answers every question with yes). Running it again is safe. A token in SHRECKNET_TOKEN is used instead of a sign-in.
How to make a package: scripts/export_game_system.py and Documentation/Engineering/ADDING_A_GAME_SYSTEM.md
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable

PACKAGE_FORMAT = "shreck-game-system/2"
READABLE_FORMATS = ("shreck-game-system/1", PACKAGE_FORMAT)
STUDIO, ENGINE = "/api/v1/ontology-studio/worlds", "/api/v1/game-engine"
DOCUMENTS = {"sheet_layout": "sheet layout", "creation": "character creation", "market": "market", "procedure": "guided steps",
             "contest": "contests", "hunt": "hunts", "play_table": "table statuses"}
# The kind of play interface that a blueprint's document is.
KINDS = {"sheet_layout": "sheet", "creation": "creation", "market": "market", "procedure": "guided", "contest": "contest", "hunt": "hunt"}
DEFINITION_FIELDS = ("data_type", "cardinality", "semantic_type", "value_schema", "definition")

# (method, path, body=None, query=None, upload=None) -> the answer's JSON; upload is (file, form fields)
Api = Callable[..., Any]


class Stop(SystemExit):
    """Ends the script with a message for people."""


class Http:
    """JSON requests to one service. An error answer stops the script with the server's own message."""

    def __init__(self, base: str, token: str | None = None):
        self.base, self.token = base.rstrip("/"), token

    def __call__(self, method: str, path: str, body: Any = None, query: dict | None = None,
                 upload: tuple[Path, dict[str, str]] | None = None) -> Any:
        text = self.fetch(method, path, body, query, upload)
        return json.loads(text) if text else None

    def fetch(self, method: str, path: str, body: Any = None, query: dict | None = None,
              upload: tuple[Path, dict[str, str]] | None = None) -> bytes:
        headers, data = {"Accept": "application/json"}, None
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        if upload:
            file, fields = upload
            mark = uuid.uuid4().hex
            parts = [f'--{mark}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                     for key, value in fields.items()]
            parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="{file.name}"\r\n'
                         "Content-Type: application/octet-stream\r\n\r\n".encode() + file.read_bytes() + b"\r\n")
            data = b"".join(parts) + f"--{mark}--\r\n".encode()
            headers["Content-Type"] = "multipart/form-data; boundary=" + mark
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers, method=method), timeout=120) as reply:
                return reply.read()
        except urllib.error.HTTPError as error:
            raise Stop(f"\nStopped: {method} {path} answered {error.code}: {error.read().decode(errors='replace')[:600]}") from error
        except urllib.error.URLError as error:
            raise Stop(f"\nStopped: can't reach {self.base} ({error.reason}). Is the stack running?") from error


class Package:
    """The files of a package folder, read and checked before anything is sent."""

    def __init__(self, folder: Path):
        def read(file: Path) -> Any:
            try:
                return json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise Stop(f"Can't read {file}: {error}") from error

        system = read(folder / "system.json")
        if not isinstance(system, dict) or system.get("format") not in READABLE_FORMATS or not system.get("name"):
            raise Stop(f"system.json needs \"format\": \"{PACKAGE_FORMAT}\" (or {READABLE_FORMATS[0]}) and a \"name\".")
        self.name, self.edition = system["name"], str(system.get("edition") or "1")
        self.ruleset = system.get("ruleset") or self.name
        self.bundle = next((folder / name for name in ("blueprints.zip", "blueprints.json") if (folder / name).is_file()), None)
        if self.bundle is None:
            raise Stop("The package has neither blueprints.zip nor blueprints.json.")
        if self.bundle.suffix == ".zip":
            try:
                with zipfile.ZipFile(self.bundle) as archive:
                    self.blueprints = [json.loads(archive.read(name)) for name in archive.namelist() if name.startswith("blueprints/")]
            except (zipfile.BadZipFile, ValueError) as error:
                raise Stop(f"Can't read {self.bundle}: {error}") from error
        else:
            self.blueprints = read(self.bundle)["blueprints"]
        self.rule_file = folder / "rules.json"
        self.rules = read(self.rule_file)["rules"] if self.rule_file.is_file() else []
        defaults = system.get("default_interfaces") or []
        self.interfaces = [read(file) for file in sorted((folder / "play-interfaces").glob("*.json"))]
        if any(not isinstance(item, dict) or not item.get("key") or (item.get("type", "user") == "user" and not item.get("for")) or not isinstance(item.get("body"), dict) for item in self.interfaces):
            raise Stop("Every file in play-interfaces needs a \"key\", a \"for\" and a \"body\".")
        # The first one that is published for a type opens by itself there.
        self.interfaces.sort(key=lambda item: item["key"] not in defaults)
        self.characters = [read(file) for file in sorted((folder / "characters").glob("*.json"))]


def _same(left: str | None, right: str | None) -> bool:
    return (left or "").strip().lower() == (right or "").strip().lower()


class Installer:
    """Installs a package into one world (`{"id", "name", "active_ontology_id"}`)."""

    def __init__(self, package: Package, world: dict, shrecknet: Api, shreckworld: Api, ask: Callable[[str], bool],
                 say: Callable[[str], None] = print):
        self.package, self.world, self.net, self.engine, self.ask, self.say = package, world, shrecknet, shreckworld, ask, say
        self.ontology = world["active_ontology_id"]
        self.studio, self.interfaces_path = f"{STUDIO}/{self.ontology}", f"{ENGINE}/ontologies/{self.ontology}/interfaces"
        self.types: dict[str, str] = {}
        self.here: dict[str, set[str]] = {}

    def run(self) -> None:
        self.blueprints()
        if self.package.rules:
            self.put_in_play(self.rules())
        if self.package.interfaces:
            self.interfaces()
        for character in self.package.characters:
            self.character(character)

    # ---- blueprints

    def blueprints(self) -> None:
        revision = self.engine("GET", self.studio + "/ontology")["revision"]
        report = self.engine("POST", self.studio + "/import",
                             upload=(self.package.bundle, {"expected_revision": str(revision), "dry_run": "false"}))
        added = ", ".join(f"{len(rows)} {kind}" for kind, rows in report["created"].items() if rows)
        self.say("Blueprints added: " + (added or "none, they are all here"))
        # An import never changes what a world already has, so what another version left is offered here.
        graph = self.engine("GET", self.studio + "/ontology")
        changes = self.differences(graph)
        if not changes:
            return
        self.say("The world has another version of:")
        for what, _, _ in changes:
            self.say("  - " + what)
        if not self.ask("Replace them with the package's version? Your own changes to them would be lost."):
            self.say("Kept. The sheet, rules and guided steps may not fit them.")
            return
        for _, path, fields in changes:
            if path.startswith("/interfaces/"):
                self.publish_interface(self.engine("GET", self.interfaces_path + path.removeprefix("/interfaces")), fields)
            else:
                graph = self.engine("PATCH", self.studio + path, {"expected_revision": graph["revision"], **fields})
        self.say("Replaced.")

    def differences(self, graph: dict) -> list[tuple[str, str, dict]]:
        """What the world has in another version: (what, path, fields), the properties before the documents that name them."""
        properties, documents = [], []
        # Where people open play interfaces, a document that differs is changed there: the blueprint's own doesn't count any more.
        about = self.engine("GET", self.interfaces_path) if any(theirs.get(key) for theirs in self.package.blueprints for key in KINDS) else {"items": []}
        opened = [item for item in about["items"] if item["enabled"] and item["published_number"] is not None]
        opened.sort(key=lambda item: not item["is_default"])

        def place(entity: dict, key: str, document: dict) -> tuple[str, dict]:
            item = next((item for item in opened if item["kind"] == KINDS.get(key) and any(_same(name, entity["name"]) for name in item["for"])), None)
            return (f"/interfaces/{item['id']}", {"body": document}) if item else (f"/entities/{entity['id']}", {key: document})

        for theirs in self.package.blueprints:
            entity = next(item for item in graph["entities"] if _same(item["name"], theirs["name"]))
            for new in theirs.get("properties", []):
                old = next(item for item in graph["properties"] if item["entity_id"] == entity["id"] and _same(item["name"], new["name"]))
                fields = {key: new[key] for key in DEFINITION_FIELDS if key in new and (new[key] or None) != (old.get(key) or None)}
                if fields:
                    properties.append((f"{entity['name']}: {old['name']}", f"/properties/{old['id']}", fields))
            documents += [(f"{entity['name']}: {label}", *place(entity, key, theirs[key]))
                          for key, label in DOCUMENTS.items() if theirs.get(key) and entity.get(key) != theirs[key]]
        return properties + documents

    # ---- rules

    def rules(self) -> list[dict]:
        """The world's rules of the package's names, added or brought up to date."""
        path = f"{ENGINE}/ontologies/{self.ontology}"
        done = self.engine("POST", path + "/rule-packs/import", upload=(self.package.rule_file, {"dry_run": "false"}))
        self.say("Rules added: " + (", ".join(rule["name"] for rule in done["created"]) or "none, they are all here"))

        def ours() -> tuple[list[dict], dict[str, str]]:
            stored = self.engine("GET", path + "/rules")
            by_name = {rule["name"].strip().lower(): rule for rule in stored}
            return [by_name[rule["name"].strip().lower()] for rule in self.package.rules], {rule["id"]: rule["name"] for rule in stored}

        found, names = ours()
        ids = {name.strip().lower(): rule_id for rule_id, name in names.items()}
        stale = [(new, old) for new, old in zip(self.package.rules, found) if _calls(new["document"], ids) != old["document"]]
        if not stale:
            return found
        self.say("The world has another version of the rules: " + ", ".join(old["name"] for _, old in stale))
        if not self.ask("Replace them with the package's version?"):
            self.say("Kept. They may roll differently.")
            return found
        # A rule is checked against the rules it calls, so those come first.
        depth = _call_depths(self.package.rules)
        for new, old in sorted(stale, key=lambda pair: depth[pair[0]["name"].strip().lower()]):
            self.engine("PUT", f"{path}/rules/{old['id']}", {
                "name": old["name"], "description": new.get("description") or "", "document": _calls(new["document"], ids),
                "expected_revision": old["revision"]})
        return ours()[0]

    def put_in_play(self, rules: list[dict]) -> None:
        """Publishes the rules as a version of the package's ruleset and lets the world play by it."""
        name, world_rules = self.package.ruleset, f"{ENGINE}/worlds/{self.world['id']}/rules"
        bound = self.engine("GET", f"{ENGINE}/ontologies/{self.ontology}/rulesets")
        ruleset = next((item for item in bound if item["name"] == name), None)
        latest = ruleset and ruleset.get("latest_version")
        entries = {entry["source"]["rule_id"]: entry["source"]["rule_revision"]
                   for entry in (ruleset or {}).get("entries", []) if entry.get("source")}
        ready = bool(latest) and ruleset["status"] == "published" and all(entries.get(rule["id"]) == rule["revision"] for rule in rules)
        in_play = self.engine("GET", world_rules)
        if ready and in_play["version_id"] == latest["id"]:
            self.say(f"Rules in play: already \"{name}\"")
            return
        if in_play["version_id"] and not self.ask(f"\"{self.world['name']}\" already plays by some rules. Use this version of \"{name}\" from now on?"):
            self.say("Rules in play: not changed. The sheets open, but only rules in play can be rolled.")
            return
        if not ready:
            latest = self.publish(ruleset, latest, rules)
            in_play = self.engine("GET", world_rules)
        self.engine("PUT", world_rules, {"version_id": latest["id"], "expected_revision": in_play["revision"]})
        active = self.engine("GET", f"{ENGINE}/worlds/{self.world['id']}/active-rules")
        self.say(f"Rules in play: {len(active['rules'])} of \"{name}\"" + (f", PROBLEMS: {active['problems']}" if active["problems"] else ""))

    def publish(self, ruleset: dict | None, latest: dict | None, rules: list[dict]) -> dict:
        if ruleset is None:
            ruleset = self.engine("POST", ENGINE + "/rulesets", {"name": self.package.ruleset, "edition": self.package.edition})
            self.engine("POST", ENGINE + "/bindings", {"ontology_id": self.ontology, "ruleset_id": ruleset["id"]})
        path = f"{ENGINE}/rulesets/{ruleset['id']}"
        if ruleset["status"] != "draft":
            self.engine("POST", path + "/reopen", query={"expected_revision": ruleset["definition_revision"]})
        for rule in rules:
            entry = self.engine("POST", f"{ENGINE}/ontologies/{self.ontology}/rules/{rule['id']}/ruleset-entries", {"ruleset_id": ruleset["id"]})
        revision = entry["definition_revision"]
        self.engine("POST", path + "/approve", query={"expected_revision": revision})
        return self.engine("POST", path + "/publish", {"expected_revision": revision, "supersedes_version_id": latest and latest["id"]})

    # ---- play interfaces

    def interfaces(self) -> None:
        """Publishes what the world lacks, by key, and offers the package's version of the others."""
        about = self.engine("GET", self.interfaces_path)
        if about["source"] == "blueprint":
            self.say("This world was switched back to its blueprint's own documents, so nobody can open play interfaces until it is switched again.")
        here = {item["key"]: item for item in about["items"]}
        added, stale = [], []
        for document in self.package.interfaces:
            item = here.get(document["key"])
            if item is None:
                self.publish_interface(self.engine("POST", self.interfaces_path, {"document": document}), document)
                added.append(document["title"])
                continue
            item = self.engine("GET", f"{self.interfaces_path}/{item['id']}")
            if item["published"] != document:
                stale.append((item, document))
        self.say("Play interfaces added: " + (", ".join(added) or "none, they are all here"))
        if not stale:
            return
        self.say("The world has another version of the play interfaces: " + ", ".join(item["title"] for item, _ in stale))
        if not self.ask("Replace them with the package's version? Earlier versions stay in their history."):
            self.say("Kept.")
            return
        for item, document in stale:
            self.publish_interface(item, document)
        self.say("Replaced.")

    def publish_interface(self, item: dict, fields: dict) -> None:
        document = {**(item["published"] or item["draft"]), **fields} if "format" not in fields else fields
        path = f"{self.interfaces_path}/{item['id']}"
        if item["draft"] != document:
            item = self.engine("PUT", path, {"document": document, "expected_revision": item["revision"]})
        item = self.engine("POST", path + "/publish", {"expected_revision": item["revision"]})
        for problem in item["problems"]:
            self.say(f"  {item['title']}: {problem['message']}")

    # ---- characters

    def character(self, file: dict) -> None:
        """Imports one exported character unless the world has one of its name and type. The caller owns it."""
        objects = f"/knowledge-graph/ontologies/{self.ontology}/objects"
        main = next(item for item in file["objects"] if item["ref"] == file["root"])
        names = self.names(main["entity"])
        if main["alias"] in names:
            self.say(f"{main['alias']}: already here")
            return
        request = {"idempotency_key": str(uuid.uuid4()), "owner_id": None, "use": {}, "file": file}
        preview = self.net("POST", objects + "/import", {**request, "dry_run": True, "preview": None})
        done = self.net("POST", objects + "/import", {**request, "dry_run": False, "preview": preview["preview"]})
        names.add(main["alias"])
        self.say(f"{main['alias']}: imported, {sum(item['action'] == 'create' for item in done['objects'])} objects")
        if done["left_out"]:
            self.say("  Left out: " + json.dumps(done["left_out"], ensure_ascii=False)[:600])

    def names(self, entity: str) -> set[str]:
        """The names that the world's objects of one type have. Read once: a package can bring hundreds of characters."""
        if not self.types:
            self.types = {item["name"].casefold(): item["id"] for item in self.engine("GET", self.studio + "/ontology")["entities"]}
        entity_id = self.types[entity.strip().casefold()]
        if entity_id not in self.here:
            names, count, total = set(), 0, 1
            while count < total:
                page = self.net("GET", f"/knowledge-graph/ontologies/{self.ontology}/objects",
                                query={"entity_id": entity_id, "skip": count, "limit": 200})
                names.update(item["alias"] for item in page["items"])
                count, total = count + len(page["items"]), page["total"] if page["items"] else 0
            self.here[entity_id] = names
        return self.here[entity_id]


def _calls(document: dict, ids: dict[str, str]) -> dict:
    """A pack's document as a world stores it: a pack names the rules that are called, a world has their ids."""
    steps = [{**step, "rule": ids.get(str(step.get("rule")).strip().lower(), step.get("rule"))} if step.get("op") == "call" else step
             for step in document.get("steps", [])]
    return {**document, "steps": steps} if "steps" in document else document


def _call_depths(rules: list[dict]) -> dict[str, int]:
    """By lower-case name: 0 for a rule that calls none of the package's rules, else one more than the deepest it calls."""
    called = {rule["name"].strip().lower(): {str(step.get("rule")).strip().lower() for step in rule["document"].get("steps", [])
                                             if step.get("op") == "call"} for rule in rules}

    def depth(name: str, above: tuple[str, ...] = ()) -> int:
        return max((depth(rule, (*above, name)) + 1 for rule in called[name] if rule in called and rule not in (*above, name)), default=0)

    return {name: depth(name) for name in called}


def sign_in(net: Http) -> None:
    """Takes the token of SHRECKNET_TOKEN, or asks for an account."""
    net.token = os.environ.get("SHRECKNET_TOKEN")
    if not net.token:
        user = input("Shrecknet user name (administrator): ").strip()
        net.token = net("POST", "/auth/token", {"username": user, "password": getpass.getpass("Password: ")})["access_token"]


def choose_world(worlds: list[dict], name: str | None) -> dict:
    worlds = [world for world in worlds if world["active_ontology_id"]]
    if not worlds:
        raise Stop("There is no world yet. Create one in ShreckOS first.")
    if name:
        found = [world for world in worlds if _same(world["name"], name)]
        if len(found) != 1:
            raise Stop(f"{len(found)} worlds are called \"{name}\". Nothing was changed.")
        return found[0]
    for number, world in enumerate(worlds, 1):
        print(f"  {number}. {world['name']}")
    answer = input("Which world? Number: ").strip()
    if not answer.isdigit() or not 1 <= int(answer) <= len(worlds):
        raise Stop("That is not a number of the list. Nothing was changed.")
    return worlds[int(answer) - 1]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Install a game system into a world.")
    parser.add_argument("package", type=Path, help="the package folder")
    parser.add_argument("--world", help="the world's name; without it the script asks")
    parser.add_argument("--yes", action="store_true", help="replace other versions without asking")
    parser.add_argument("--shrecknet", default="http://localhost:8100")
    parser.add_argument("--shreckworld", default="http://localhost:8121")
    args = parser.parse_args(argv)
    package = Package(args.package)
    net = Http(args.shrecknet)
    sign_in(net)
    world = choose_world(net("GET", "/worlds"), args.world)
    print(f"{package.name} -> {world['name']}")

    def ask(question: str) -> bool:
        return args.yes or input(question + " (y/n) ").strip().lower() == "y"

    Installer(package, world, net, Http(args.shreckworld, net.token), ask).run()
    print("Ready.")


if __name__ == "__main__":
    main()
