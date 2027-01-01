#!/usr/bin/env python3
"""Writes the game system that one of your worlds plays by into a package folder, which `install_game_system.py` puts into any other world.

    python scripts/export_game_system.py <new folder> --name "Rust and Rain Rule Set v1" [--edition 1] [--world NAME] [--character "Mo"]...

Needs Python 3.10+ and nothing else, an administrator account, and running Shrecknet and ShreckWorld. It writes the blueprints,
the rules that are in play (with the rules they call), the published play interfaces, the chosen characters with what belongs to them, and `system.json`. It changes nothing in
the world and never writes into a folder that has files. A token in SHRECKNET_TOKEN is used instead of a sign-in.
The way there: Documentation/Engineering/ADDING_A_GAME_SYSTEM.md
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from install_game_system import ENGINE, KINDS, PACKAGE_FORMAT, STUDIO, Http, Package, Stop, choose_world, sign_in  # noqa: E402

# (method, path, body=None, query=None) -> the answer's bytes
Fetch = Callable[..., bytes]


class Exporter:
    """Collects the package of one world (`{"id", "name", "active_ontology_id"}`)."""

    def __init__(self, world: dict, shrecknet: Fetch, shreckworld: Fetch, say: Callable[[str], None] = print):
        self.world, self.net, self.engine, self.say = world, shrecknet, shreckworld, say
        self.ontology = world["active_ontology_id"]

    def run(self, folder: Path, name: str, edition: str = "1", characters: list[str] | None = None) -> Package:
        if folder.exists() and any(folder.iterdir()):
            raise Stop(f"{folder} has files already. Choose a new folder. Nothing was written.")
        # Everything is fetched before the first file is written, so a failure leaves no half package.
        opened = json.loads(self.engine("GET", f"{ENGINE}/ontologies/{self.ontology}/interfaces/export"))["interfaces"]
        system = {"format": PACKAGE_FORMAT, "name": name, "edition": edition,
                  "default_interfaces": [item["document"]["key"] for item in opened if item["is_default"]]}
        files = {"system.json": _text(system), "blueprints.zip": without_documents(self.engine("GET", f"{STUDIO}/{self.ontology}/export")),
                 "rules.json": self.rules(), **{f"play-interfaces/{item['document']['key']}.json": _text(item["document"]) for item in opened}}
        for alias in characters or []:
            file = "characters/" + (re.sub(r"[^\w]+", "-", alias.lower()).strip("-") or "character") + ".json"
            if file in files:
                raise Stop(f"Two characters would be written to {file}. Nothing was written.")
            files[file] = self.character(alias)
        for path, content in files.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_bytes(content)
        package = Package(folder)  # reads it as the installer will
        self.say(f"{name}: {len(package.blueprints)} blueprints, {len(package.rules)} rules, {len(package.interfaces)} play interfaces, {len(package.characters)} characters -> {folder}")
        return package

    def rules(self) -> bytes:
        """The rules in play. What was saved and isn't in play is named, because nobody has played with it."""
        path = f"{ENGINE}/ontologies/{self.ontology}"
        active = json.loads(self.engine("GET", f"{ENGINE}/worlds/{self.world['id']}/active-rules"))
        if not active["rules"]:
            raise Stop("The world has no rules in play. Publish its ruleset and select it first. Nothing was written.")
        if active["problems"]:
            raise Stop(f"The rules in play have problems: {active['problems']}. Nothing was written.")
        in_play = {rule["name"].strip().lower() for rule in active["rules"]}
        stored = json.loads(self.engine("GET", path + "/rules"))
        chosen = [rule for rule in stored if rule["name"].strip().lower() in in_play]
        missing = in_play - {rule["name"].strip().lower() for rule in chosen}
        if missing:
            raise Stop(f"Rules in play that the world no longer has: {', '.join(sorted(missing))}. Nothing was written.")
        left_out = [rule["name"] for rule in stored if rule not in chosen]
        if left_out:
            self.say("Not in play, so left out: " + ", ".join(left_out))
        selected = json.loads(self.engine("GET", f"{ENGINE}/worlds/{self.world['id']}/rules"))["version_id"]
        ruleset = next((item for item in json.loads(self.engine("GET", path + "/rulesets"))
                        if (item.get("latest_version") or {}).get("id") == selected), {"entries": []})
        published = {entry["source"]["rule_id"]: entry["source"]["rule_revision"] for entry in ruleset["entries"] if entry.get("source")}
        newer = [rule["name"] for rule in chosen if published.get(rule["id"]) != rule["revision"]]
        if newer:
            self.say("CHANGED since they were put in play (the package has the saved version): " + ", ".join(newer))
        return self.engine("POST", path + "/rule-packs/export", {"rule_ids": [rule["id"] for rule in chosen]})

    def character(self, alias: str) -> bytes:
        objects = f"/knowledge-graph/ontologies/{self.ontology}/objects"
        found = [item for item in json.loads(self.net("GET", objects, query={"search": alias, "limit": 50}))["items"] if item["alias"] == alias]
        if len(found) != 1:
            raise Stop(f"{len(found)} objects are called \"{alias}\". Nothing was written.")
        return self.net("GET", f"{objects}/{found[0]['id']}/export")


def _text(value: object) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def without_documents(bundle: bytes) -> bytes:
    """The blueprint bundle without the documents that the package has as play interfaces."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(bundle)) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        for name in old.namelist():
            content = old.read(name)
            if name.startswith("blueprints/"):
                content = _text({key: value for key, value in json.loads(content).items() if key not in KINDS})
            new.writestr(name, content)
    return out.getvalue()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Write a world's game system into a package folder.")
    parser.add_argument("folder", type=Path, help="a new folder for the package")
    parser.add_argument("--name", required=True, help="the name of the Rule Set with its version, such as \"Rust and Rain Rule Set v1\"")
    parser.add_argument("--edition", default="1", help="the edition of the game")
    parser.add_argument("--world", help="the world's name; without it the script asks")
    parser.add_argument("--character", action="append", metavar="NAME", help="an example character; may be repeated")
    parser.add_argument("--shrecknet", default="http://localhost:8100")
    parser.add_argument("--shreckworld", default="http://localhost:8121")
    args = parser.parse_args(argv)
    net = Http(args.shrecknet)
    sign_in(net)
    world = choose_world(net("GET", "/worlds"), args.world)
    Exporter(world, net.fetch, Http(args.shreckworld, net.token).fetch).run(args.folder, args.name, args.edition, args.character)


if __name__ == "__main__":
    main()
