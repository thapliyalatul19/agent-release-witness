# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The ``arw`` front door, and the licence and author facts every file must carry."""
import re
import sys
from pathlib import Path

import pytest

from agent_release_witness import __version__
from agent_release_witness.cli import TOOLS, main

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    tomllib = None

REPO = Path(__file__).resolve().parent.parent
SKIP_PARTS = {".venv", "dist", "build", "__pycache__", "arw-demo", ".git", ".pytest_cache"}


def repo_files(*suffixes):
    for path in REPO.rglob("*"):
        if path.is_file() and not SKIP_PARTS.intersection(path.relative_to(REPO).parts):
            if not suffixes or path.suffix in suffixes or path.name in suffixes:
                yield path


def test_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"arw {__version__}"


def test_tools_lists_all_seven(capsys):
    assert main(["tools"]) == 0
    out = capsys.readouterr().out
    assert len(TOOLS) == 7
    for name in TOOLS:
        assert f"arw {name}" in out


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "arw demo" in capsys.readouterr().out


def test_unknown_command_is_a_usage_error(capsys):
    assert main(["nonsense"]) == 64
    capsys.readouterr()


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_each_tool_answers_help_through_arw(name, capsys):
    assert main([name, "--help"]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def test_passthrough_returns_the_tools_own_exit_code(tmp_path, capsys):
    missing = tmp_path / "no-such-policy.yaml"
    assert main(["gate", "check", str(missing)]) != 0
    capsys.readouterr()


# ---------------------------------------------------------------- licence and author

def test_every_python_file_carries_the_licence_header():
    missing = []
    for path in repo_files(".py"):
        rel = path.relative_to(REPO)
        if "examples" in rel.parts:  # hash-pinned fixtures and generated tests
            continue
        head = path.read_text(encoding="utf-8")[:400]
        if "Copyright 2026 Atul Thapliyal" not in head or "SPDX-License-Identifier: Apache-2.0" not in head:
            missing.append(str(rel))
    assert missing == []


def test_licence_files():
    licence = (REPO / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in licence and "Version 2.0, January 2004" in licence
    notice = (REPO / "NOTICE").read_text(encoding="utf-8")
    assert notice.startswith("Agent Release Witness\nCopyright 2026 Atul Thapliyal\n")
    assert "The OpenTelemetry Authors" in notice  # the one third-party fixture is credited


@pytest.mark.skipif(tomllib is None, reason="tomllib needs Python 3.11")
def test_package_metadata_names_one_author():
    meta = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert meta["authors"] == [{"name": "Atul Thapliyal"}]
    assert meta["maintainers"] == [{"name": "Atul Thapliyal"}]
    assert meta["license"] == "Apache-2.0"
    assert meta["scripts"]["arw"] == "agent_release_witness.cli:main"


def test_citation_names_one_author():
    text = (REPO / "CITATION.cff").read_text(encoding="utf-8")
    assert text.count("family-names:") == 1 and "family-names: Thapliyal" in text
    assert "license: Apache-2.0" in text


CREDIT = re.compile(r"co-authored-by|generated with|built by (chatgpt|claude|an ai)|written by (chatgpt|claude)", re.I)
OLD_LICENCE = re.compile(r"\bMIT licen[sc]e|\bMIT\. See|license\s*=\s*\"MIT\"|licensed under the MIT", re.I)


def test_no_other_credit_line_and_no_old_licence_claim():
    hits = []
    for path in repo_files(".md", ".toml", ".cff", ".yml", ".yaml", ".py", ".json", "NOTICE"):
        if path.name == Path(__file__).name:
            continue
        if "regression-161" in path.parts:  # names the licence of pydantic-ai, the project that example studies
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in (CREDIT, OLD_LICENCE):
            found = pattern.search(text)
            if found:
                hits.append(f"{path.relative_to(REPO)}: {found.group(0)!r}")
    assert hits == []


def test_no_bundled_third_party_archive():
    archives = [str(p.relative_to(REPO)) for p in repo_files(".whl", ".zip", ".gz", ".egg")]
    assert archives == []
