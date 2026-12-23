"""Writes `docs/reference/`: one page for each class of the SDK, from its source.

Don't edit those pages. What a page has to say beyond docstrings and signatures belongs into the file of the same name in
`docs/reference_notes/`, which is added at its end; links there are written as seen from `docs/reference/`.
`tests/test_reference_docs.py` fails when the pages are older than the source.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "shrecknet_client"
OUT_DIR = ROOT / "docs" / "reference"
NOTES_DIR = ROOT / "docs" / "reference_notes"
# Page -> its class and the module that holds it, in the order of the index.
CLASSES = {
    "async-client.md": ("AsyncShrecknetClient", "client.py"),
    "shrecknet.md": ("Shrecknet", "__init__.py"),
    "shreckworld.md": ("ShreckWorldAPI", "shreckworld.py"),
    "character-agents.md": ("CharacterAgentsAPI", "resources.py"),
    "character-companion.md": ("CharacterCompanionAPI", "character_companion.py"),
    "worlds.md": ("WorldsAPI", "resources.py"),
    "ontologies.md": ("OntologiesAPI", "resources.py"),
    "ontology-instances.md": ("OntologyInstancesAPI", "resources.py"),
    "knowledge-graph.md": ("KnowledgeGraphAPI", "knowledge_graph.py"),
}


def _get_source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _find_class(module: ast.Module, class_name: str) -> ast.ClassDef:
    for node in module.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return node
    raise ValueError(f"Class not found: {class_name}")


def _doc_of(node: ast.AST) -> str:
    return ast.get_docstring(node) or "No description."


def _sig_of(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = []
    pos = fn.args.args
    defaults = [None] * (len(pos) - len(fn.args.defaults)) + list(fn.args.defaults)
    for a, d in zip(pos, defaults):
        name = a.arg
        if d is not None:
            try:
                default_src = ast.unparse(d)
            except Exception:
                default_src = "..."
            args.append(f"{name}={default_src}")
        else:
            args.append(name)
    if fn.args.vararg:
        args.append(f"*{fn.args.vararg.arg}")
    if fn.args.kwonlyargs:
        if not fn.args.vararg:
            args.append("*")
        for arg, default in zip(fn.args.kwonlyargs, fn.args.kw_defaults):
            args.append(arg.arg if default is None else f"{arg.arg}={ast.unparse(default)}")
    if fn.args.kwarg:
        args.append(f"**{fn.args.kwarg.arg}")
    return f"({', '.join(args)})"


def _method_block(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    return f"### `{fn.name}{_sig_of(fn)}`\n\n{_doc_of(fn)}\n"


def _class_page(title: str, class_node: ast.ClassDef, notes: str) -> str:
    """Every public method in the order of the source, then what was written by hand about the class."""
    lines = [f"# {title}", "", _doc_of(class_node), "", "## Methods", ""]
    lines += [_method_block(node) for node in class_node.body
              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_")]
    page = "\n".join(lines).strip() + "\n"
    return f"{page}\n## Notes\n\n{notes.strip()}\n" if notes else page


def pages() -> dict[str, str]:
    """The text of every reference page by its file name."""
    found = {"index.md": "# API Reference (Generated)\n\nGenerated from SDK source docstrings and method signatures.\n\n"
             + "".join(f"- [{name}](./{page})\n" for page, (name, _) in CLASSES.items())}
    for page, (name, source) in CLASSES.items():
        notes = NOTES_DIR / page
        found[page] = _class_page(name, _find_class(ast.parse(_get_source(PACKAGE / source)), name),
                                  _get_source(notes) if notes.exists() else "")
    return found


def main(only: set[str] | None = None) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, content in pages().items():
        if only is None or name in only:
            (OUT_DIR / name).write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Generate SDK API reference pages")
    parser.add_argument("--only", nargs="+", help="Write only these reference filenames (including index.md)")
    options = parser.parse_args()
    main(set(options.only) if options.only else None)
