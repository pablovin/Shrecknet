"""The reference pages are what the generator writes from the source and the notes."""
from __future__ import annotations

import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_reference_is_up_to_date():
    pages = runpy.run_path(str(ROOT / "scripts" / "generate_reference_docs.py"))["pages"]()
    stored = {path.name: path.read_text(encoding="utf-8") for path in (ROOT / "docs" / "reference").glob("*.md")}
    assert sorted(stored) == sorted(pages)
    stale = [name for name, text in pages.items() if stored[name] != text]
    assert not stale, f"Run scripts/generate_reference_docs.py: {stale}"


def test_every_note_has_its_page():
    notes = {path.name for path in (ROOT / "docs" / "reference_notes").glob("*.md")}
    assert notes <= {path.name for path in (ROOT / "docs" / "reference").glob("*.md")}
