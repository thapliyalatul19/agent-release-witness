# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The Claude Code plugin files parse and keep the contract the docs describe."""
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "plugins" / "release-witness"
FILES = [
    REPO / ".claude-plugin" / "marketplace.json",
    PLUGIN / ".claude-plugin" / "plugin.json",
    PLUGIN / "commands" / "release-witness.md",
    REPO / "docs" / "PLUGIN.md",
]
# Credit lines and machine-specific strings must never appear in the plugin files.
BAD = re.compile(
    r"co-authored[-]by|generated[ ]with|claude\.com/claude-code|[A-Z]:\\Users|/Users/|/home/[a-z]+/",
    re.I,
)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_plugin_manifest_fields():
    m = load(PLUGIN / ".claude-plugin" / "plugin.json")
    assert m["name"] == "release-witness"
    assert re.fullmatch(r"\d+\.\d+\.\d+", m["version"])
    assert m["author"] == {"name": "Atul Thapliyal"}
    assert m["license"] == "Apache-2.0"


def test_marketplace_lists_the_plugin():
    m = load(REPO / ".claude-plugin" / "marketplace.json")
    assert m["owner"] == {"name": "Atul Thapliyal"}
    (entry,) = m["plugins"]
    assert entry["name"] == "release-witness"
    assert (REPO / entry["source"] / ".claude-plugin" / "plugin.json").is_file()


def test_command_has_frontmatter_and_install_hint():
    text = (PLUGIN / "commands" / "release-witness.md").read_text(encoding="utf-8")
    head = re.match(r"---\n(.*?)\n---\n", text, re.S)
    assert head, "frontmatter missing"
    assert "description:" in head.group(1)
    assert "pip install agent-release-witness" in text


def test_no_credit_line_or_private_string():
    for f in FILES:
        if f.exists():
            assert not BAD.search(f.read_text(encoding="utf-8")), f
