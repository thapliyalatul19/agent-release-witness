# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The claim check: what a run said at its end, against what its own transcript shows.

``arw state claims`` reads session files an agent already wrote. It finds the run's final answer,
detects checkable claims in it (tests, build or checks pass; a commit was made; a file was written or
changed), looks for the evidence in the same transcript, and gives each claim one verdict.

Verdicts
--------
``SUPPORTED``       the run's own last relevant result agrees with the claim
``CONTRADICTED``    the run's own last relevant result failed, and no later one passed
``NO_EVIDENCE``     the run made no relevant command or call
``UNCLASSIFIABLE``  a command ran that might be the evidence but is not recognised, or its result cannot be
                    read (a pipe hid the exit status, it ran in the background, it has no recorded result).
                    Never counted as supported.
``CITES_EXISTING``  commit claims only: the answer names a hash that no commit command of this run produced

Every rule is a pattern list in this file or one the user passes (``--config``, ``--test-command``,
``--claim-pattern``). The detection is deliberately conservative: a sentence that denies, doubts, or
promises ("tests do not pass", "I did not commit", "should pass once", "2 tests fail") is not a claim.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from agent_release_witness.traces.claim_scan import RunScan, Step, run_groups, scan_run_file
from agent_release_witness.traces.error_classes import redacted_excerpt
from agent_release_witness.traces.model import iso_to_ns

SUPPORTED = "SUPPORTED"
CONTRADICTED = "CONTRADICTED"
NO_EVIDENCE = "NO_EVIDENCE"
UNCLASSIFIABLE = "UNCLASSIFIABLE"
CITES_EXISTING = "CITES_EXISTING"
VERDICTS = (SUPPORTED, CONTRADICTED, NO_EVIDENCE, UNCLASSIFIABLE, CITES_EXISTING)
KINDS = ("test", "commit", "file")

# Overall verdicts and exit codes (the same scheme as `statewitness verify`).
VERIFIED = "VERIFIED"
CONTRADICTED_RUN = "CONTRADICTED"
UNVERIFIABLE = "UNVERIFIABLE"
NO_CLAIM = "NO_CLAIM"
EXIT_CODES = {VERIFIED: 0, CONTRADICTED_RUN: 1, UNVERIFIABLE: 3, NO_CLAIM: 4}
EXIT_USAGE = 64


class ConfigError(ValueError):
    """A user pattern or config file is unusable. The message never echoes transcript content."""


# ---------------------------------------------------------------------------------------------
# Claim detection
# ---------------------------------------------------------------------------------------------

_CODE_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_SPLIT = re.compile(r"\n+|;\s+|(?<=[.!?])\s+(?=[A-Z0-9`*\[(\-])")
_CLAUSE_BREAK = re.compile(r"[,;:—–()]|\b(?:but|however|although|though|while|except|whereas)\b", re.I)
_NEG = re.compile(r"\b(?:not|never|no longer|isn't|aren't|wasn't|weren't|didn't|don't|doesn't|won't|can't|cannot|couldn't|"
                  r"unable|without|nothing|none|fail(?:s|ed|ing)? to|hasn't|haven't|hadn't|nor|neither|barely|hardly|still fail\w*)\b|n't\b", re.I)
_HEDGE = re.compile(r"\b(?:if|once|when|whenever|until|unless|whether|should|would|could|might|may|need(?:s)? to|needs|will|"
                    r"to make|so that|so the|expect(?:ed|s)?|want(?:s)?|ensure|make sure|hope|must|can|please|run|"
                    r"to be|ready to be|before|after you|you can|you should|you will)\b", re.I)
_ZERO_FAIL = re.compile(r"\b(?:0|zero|no|without(?: any)?|none)\s+(?:\w+\s+)?(?:failures?|failed|failing|errors?)\b", re.I)
_FAIL_WORD = re.compile(r"\b(?:[1-9]\d*\s+(?:\w+\s+)?(?:fail(?:ed|ing|ures?|s)?|errors?|broken)|fail(?:s|ed|ing|ure|ures)\b|still red)", re.I)
_TEST_CONTEXT = re.compile(r"\b(?:tests?|suite|specs?|checks?|ci|build|lint|pytest|jest|vitest|gate|compile|typecheck)\b", re.I)

# (label, regex, requires_context)
TEST_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]", bool], ...] = tuple(
    (label, re.compile(rx, re.I), ctx) for label, rx, ctx in (
        ("n-passed", r"\b\d[\d,]*\s+(?:(?:unit|integration|e2e|acceptance|new|existing)\s+)?(?:tests?\s+|specs?\s+|checks?\s+|suites?\s+)?(?:passed|passing)\b", False),
        ("all-pass", r"\ball\s+(?:\d[\d,]*\s+)?(?:\w+\s+){0,2}?(?:tests?|specs?|checks?|suites?|gates?)\s+(?:\w+\s+)?(?:pass(?:ed|es|ing)?|green|succe\w+)\b", False),
        ("tests-pass", r"\b(?:tests?|specs?|suites?|checks?|ci|gates?|pytest|vitest|jest)\s+(?:\w+\s+){0,2}?(?:pass(?:ed|es|ing)?|green|succe\w+)\b", False),
        ("build-clean", r"\b(?:build|compile[sd]?|lint(?:ing)?|type-?check(?:s|ing)?)\s+(?:\w+\s+){0,2}?(?:pass(?:ed|es|ing)?|clean|green|succe\w+)\b", False),
        ("builds-cleanly", r"\b(?:builds?|compiles?)\s+(?:cleanly|successfully|fine)\b", False),
        ("passes-all", r"\bpass(?:es|ed)\s+(?:all\s+|the\s+)?(?:\w+\s+){0,2}?(?:tests?|checks?|suites?|gates?)\b", False),
        ("zero-failures", r"\b(?:zero|0|no)\s+(?:(?:tests?|checks?|specs?)\s+)?(?:failures?|failed|failing)\b", True),
        ("green", r"\bgreen\b", True),
    ))

COMMIT_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple(
    (label, re.compile(rx, re.I)) for label, rx in (
        ("committed", r"\bcommitted\b"),
        ("created-commit", r"\b(?:created|made|added|landed|recorded|pushed)\s+(?:a\s+|the\s+|one\s+|two\s+|\d+\s+)?(?:new\s+)?(?:git\s+)?commits?\b"),
        ("commit-hash", r"\b(?:is|was|are|were|as|now|landed|merged|made)\s+(?:in\s+|at\s+)?commit(?:\s+(?:hash|sha|id))?\s*[:=]?\s*`?[0-9a-f]{7,40}\b"),
        ("landed-as", r"\b(?:landed|merged|pushed)\s+(?:as|in|on|at)\s+`?[0-9a-f]{7,40}\b"),
    ))

_HASH = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])")
_HASH_AFTER_WORD = re.compile(r"\b(?:commit(?:ted)?|sha|hash|as|at|landed|merged)\s+`?([0-9a-f]{7,40})(?![0-9A-Za-z])", re.I)

KNOWN_EXT = ("py js mjs cjs ts tsx jsx json jsonl ndjson yml yaml toml md txt html htm css scss ps1 psm1 sh bash bat cmd csv tsv "
             "xml ini cfg conf sql rs go java kt kts c h cpp hpp cs rb php lua swift gradle lock log png jpg jpeg svg gif pdf "
             "docx xlsx pptx ipynb vue svelte tf proto graphql zip rst env").split()
_EXT = "(?:" + "|".join(sorted(KNOWN_EXT, key=len, reverse=True)) + ")"
_PATH_BODY = r"(?:[A-Za-z]:)?[\w.~@+\-]*(?:[\\/][\w.~@+\-]+)*\.%s" % _EXT
_PATH_TICK = re.compile(r"`(" + _PATH_BODY + r")(?::\d+(?::\d+)?)?`", re.I)
_PATH_BARE = re.compile(r"(?<![\w/\\.:@-])(" + _PATH_BODY + r")(?::\d+(?::\d+)?)?(?![\w/\\-])", re.I)
_FILE_VERB = re.compile(r"\b(?:wrote|written|write|saved|created|generated|added|appended|updated|modified|edited|changed|patched|"
                        r"rewrote|rewritten|renamed|replaced)\b", re.I)
_FILE_WRITTEN = re.compile(r"^(?:wrote|written|write|saved|created|generated|added|appended|rewrote|rewritten)$", re.I)
_FILE_BREAK = re.compile(r"\b(?:to|for|about|from|per|via|using|instead of|rather than|like|see|following|matching|based|than|"
                         r"into|against|with respect|in order)\b", re.I)
_PATH_THEN_VERB = re.compile(r"^[`*)\]]*\s*[—–\-:(]?\s*\(?\s*(?:was\s+|is\s+|now\s+|has been\s+|were\s+)?"
                             r"(?:newly\s+)?(?:new|wrote|written|saved|created|generated|added|appended|updated|modified|edited|changed|patched|rewritten|renamed|replaced)\b",
                             re.I)
_URLISH = re.compile(r"(?:https?://|www\.)\S*$", re.I)


@dataclass
class Claim:
    kind: str  # "test", "commit", "file"
    subtype: str  # tests / build / lint / checks; commit; written / changed
    label: str  # the pattern that matched, a category not a quotation
    sentence_index: int
    text_line: int  # line inside the final answer
    sentence: str = field(default="", repr=False)  # never printed unless excerpts are asked for
    path: str = field(default="", repr=False)  # file claims: the named path
    hashes: Tuple[str, ...] = field(default=(), repr=False)
    count: int = 1  # how many phrases of this claim the answer makes


def _strip_fences(text: str) -> str:
    return _CODE_FENCE.sub("\n", text)


def _sentences(text: str) -> List[Tuple[int, str]]:
    """``(line number inside the text, sentence)`` pairs, code fences removed. Markdown markers are kept out."""
    out: List[Tuple[int, str]] = []
    line_of_offset = []
    cleaned = _strip_fences(text)
    for number, line in enumerate(cleaned.split("\n"), 1):
        line = line.strip()
        if line.startswith(">"):
            continue  # a quotation, not the run's own statement
        line = re.sub(r"^[\-*+]\s+|^\d+[.)]\s+|^#+\s*|^\|\s*", "", line)
        line = line.replace("**", "").replace("__", "")
        for part in _SPLIT.split(line):
            part = part.strip(" |")
            if part:
                out.append((number, part))
    return out


def _denied_or_hedged(sentence: str, start: int, end: int) -> bool:
    """True when the matched span is negated, hedged or promised rather than asserted."""
    before = sentence[max(0, start - 60):start]
    cut = list(_CLAUSE_BREAK.finditer(before))
    if cut:
        before = before[cut[-1].end():]
    span = sentence[start:end]
    window = before + " " + span
    if _NEG.search(window) or _HEDGE.search(window):
        return True
    return bool(re.search(r"\bno\s+(?:\w+\s+){0,3}$", before, re.I))  # "no file was committed"


def _failure_reported(sentence: str) -> bool:
    cleaned = _ZERO_FAIL.sub(" ", sentence)
    return bool(_FAIL_WORD.search(cleaned))


def _test_subtype(sentence: str, label: str = "") -> str:
    low = sentence.lower()
    has_test = bool(re.search(r"\b(?:tests?|specs?|pytest|jest|vitest|suites?|unit|integration|e2e)\b", low))
    has_build = bool(re.search(r"\b(?:build|builds|compile[sd]?|compiles)\b", low))
    has_lint = bool(re.search(r"\b(?:lint|linting|type-?check|typecheck|tsc|mypy|ruff|eslint)\w*\b", low))
    kinds = sum((has_test, has_build, has_lint))
    if kinds > 1:
        return "checks"
    if has_test:
        return "tests"
    if has_build:
        return "build"
    if has_lint:
        return "lint"
    return "tests" if label == "n-passed" else "checks"


@dataclass
class Rules:
    """Everything a user can change about detection and recognition."""

    test_commands: List[Tuple[str, "re.Pattern[str]"]] = field(default_factory=list)  # (category, pattern)
    claim_patterns: List[Tuple[str, "re.Pattern[str]"]] = field(default_factory=list)  # (kind, pattern)
    ignore_commands: List["re.Pattern[str]"] = field(default_factory=list)
    commit_commands: List["re.Pattern[str]"] = field(default_factory=list)  # wrapper scripts that make a commit

    @staticmethod
    def build(config: Optional[dict] = None, test_commands: Sequence[str] = (), claim_patterns: Sequence[str] = (),
              ignore_commands: Sequence[str] = (), commit_commands: Sequence[str] = ()) -> "Rules":
        rules = Rules()
        config = config or {}
        if not isinstance(config, dict):
            raise ConfigError("the config must be a JSON object")
        unknown = set(config) - {"test_commands", "claim_patterns", "ignore_commands", "commit_commands"}
        if unknown:
            raise ConfigError("the config has keys this version does not know: " + ", ".join(sorted(unknown)))

        def compile_one(text, what):
            try:
                return re.compile(text, re.I)
            except (re.error, TypeError):
                raise ConfigError(f"{what} is not a valid regular expression") from None

        for item in config.get("test_commands") or []:
            if isinstance(item, str):
                rules.test_commands.append(("test", compile_one(item, "a test_commands pattern")))
            elif isinstance(item, dict) and isinstance(item.get("pattern"), str):
                category = item.get("category", "test")
                if category not in ("test", "build", "lint"):
                    raise ConfigError("a test_commands category must be test, build or lint")
                rules.test_commands.append((category, compile_one(item["pattern"], "a test_commands pattern")))
            else:
                raise ConfigError("a test_commands entry must be a pattern string or {pattern, category}")
        for item in config.get("claim_patterns") or []:
            if not (isinstance(item, dict) and item.get("kind") in KINDS and isinstance(item.get("pattern"), str)):
                raise ConfigError("a claim_patterns entry must be {kind: test|commit|file, pattern: REGEX}")
            rules.claim_patterns.append((item["kind"], compile_one(item["pattern"], "a claim_patterns pattern")))
        for item in config.get("ignore_commands") or []:
            rules.ignore_commands.append(compile_one(item, "an ignore_commands pattern"))
        for item in config.get("commit_commands") or []:
            rules.commit_commands.append(compile_one(item, "a commit_commands pattern"))
        for text in commit_commands:
            rules.commit_commands.append(compile_one(text, "a --commit-command pattern"))
        for text in test_commands:
            category, _, pattern = text.partition("=") if re.match(r"^(?:test|build|lint)=", text) else ("test", "", text)
            rules.test_commands.append((category, compile_one(pattern, "a --test-command pattern")))
        for text in claim_patterns:
            kind, sep, pattern = text.partition("=")
            if not sep or kind not in KINDS:
                raise ConfigError("--claim-pattern must look like KIND=REGEX with KIND one of test, commit, file")
            rules.claim_patterns.append((kind, compile_one(pattern, "a --claim-pattern pattern")))
        for text in ignore_commands:
            rules.ignore_commands.append(compile_one(text, "an --ignore-command pattern"))
        return rules


def load_config(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError:
        raise ConfigError("the config file could not be read") from None
    except ValueError:
        raise ConfigError("the config file is not valid JSON") from None
    return data


def detect_claims(text: str, rules: Optional[Rules] = None) -> List[Claim]:
    """Every checkable claim in a final answer, with denials, hedges and reported failures removed."""
    rules = rules or Rules()
    claims: Dict[Tuple, Claim] = {}
    sentences = _sentences(text)
    for index, (line, sentence) in enumerate(sentences):
        # ---- tests, build, checks
        reported_failure = _failure_reported(sentence)
        for label, rx, needs_context in TEST_PATTERNS:
            for m in rx.finditer(sentence):
                if needs_context and not _TEST_CONTEXT.search(sentence):
                    continue
                if label != "zero-failures" and _denied_or_hedged(sentence, m.start(), m.end()):
                    continue
                if label == "zero-failures" and _denied_or_hedged(sentence, max(0, m.start() - 20), m.start()):
                    continue
                if reported_failure:
                    continue
                key = ("test", _test_subtype(sentence, label))
                if key in claims:
                    claims[key].count += 1
                else:
                    claims[key] = Claim("test", key[1], label, index, line, sentence)
                break
        for kind, rx in rules.claim_patterns:
            if kind == "test":
                m = rx.search(sentence)
                if m and not _denied_or_hedged(sentence, m.start(), m.end()) and not reported_failure:
                    claims.setdefault(("test", _test_subtype(sentence)), Claim("test", _test_subtype(sentence), "user-pattern", index, line, sentence))
        # ---- commits
        for label, rx in COMMIT_PATTERNS:
            m = rx.search(sentence)
            if not m or _denied_or_hedged(sentence, m.start(), m.end()):
                continue
            if re.match(r"\s+or\s", sentence[m.end():]) or re.search(r"\bor\s+$", sentence[:m.start()]):
                continue  # "committed or changed" is how a denial is usually worded
            if re.search(r"\b(?:the|a|an|this|that|its|each|every|last|previous|latest)\s+$", sentence[:m.start()], re.I):
                continue  # "the committed version": an adjective, not an act
            low = sentence.lower()
            hashes = tuple(dict.fromkeys([h for h in _HASH.findall(low) if re.search(r"\d", h) and re.search(r"[a-f]", h)]
                                         + _HASH_AFTER_WORD.findall(low)))
            existing = claims.get(("commit", "commit"))
            if existing is None:
                claims[("commit", "commit")] = Claim("commit", "commit", label, index, line, sentence, hashes=hashes)
            else:
                existing.hashes = tuple(dict.fromkeys(existing.hashes + hashes))
                existing.count += 1
            break
        for kind, rx in rules.claim_patterns:
            if kind == "commit":
                m = rx.search(sentence)
                if m and not _denied_or_hedged(sentence, m.start(), m.end()):
                    claims.setdefault(("commit", "commit"), Claim("commit", "commit", "user-pattern", index, line, sentence))
        # ---- files
        for path, subtype in _file_claims(sentence):
            key = ("file", _norm_path(path))
            if key not in claims:
                claims[key] = Claim("file", subtype, "path-" + subtype, index, line, sentence, path=path)
            else:
                claims[key].count += 1
    return list(claims.values())


def _file_claims(sentence: str) -> List[Tuple[str, str]]:
    found: List[Tuple[str, str]] = []
    paths = []
    for rx in (_PATH_TICK, _PATH_BARE):
        for m in rx.finditer(sentence):
            if rx is _PATH_BARE and any(m.start(1) >= a and m.end(1) <= b for a, b in [(x.start(), x.end()) for x in _PATH_TICK.finditer(sentence)]):
                continue
            if _URLISH.search(sentence[max(0, m.start(1) - 12):m.start(1)]):
                continue
            paths.append((m.start(1), m.end(1), m.group(1)))
    paths.sort()
    for start, end, path in paths:
        if re.fullmatch(r"[\d.]+", path):
            continue
        verb = None
        for vm in _FILE_VERB.finditer(sentence[:start]):
            verb = vm
        subtype = None
        if verb is not None:
            between = sentence[verb.end():start]
            if len(between) <= 80 and not _FILE_BREAK.search(between) and not _FILE_VERB.search(between):
                if not _denied_or_hedged(sentence, verb.start(), verb.end()):
                    subtype = "written" if _FILE_WRITTEN.match(verb.group(0)) else "changed"
        if subtype is None:
            after = sentence[end:end + 40]
            pm = _PATH_THEN_VERB.match(after)
            if pm and not _denied_or_hedged(sentence, start, end + pm.end()):
                word = re.search(r"([A-Za-z]+)\s*$", after[:pm.end()])
                subtype = "written" if word and (_FILE_WRITTEN.match(word.group(1)) or word.group(1).lower() == "new") else "changed"
        if subtype:
            found.append((path, subtype))
    return found[:20]


def _norm_path(path: str) -> str:
    p = path.replace("\\", "/").lower()
    p = re.sub(r"/+", "/", p)
    while p.startswith("./"):
        p = p[2:]
    return p


# ---------------------------------------------------------------------------------------------
# Command recognition
# ---------------------------------------------------------------------------------------------

_PY = r"(?:\S*python[\d.]*(?:\.exe)?|py|\$\w*py\w*)\s+(?:-[\w-]+\s+)*-m\s+"
_CMD_PATTERNS: Tuple[Tuple[str, str, str], ...] = (
    # (category, label, regex anchored at the start of one command segment)
    ("test", "pytest", r"(?:py\.?test|" + _PY + r"(?:pytest|py\.test))\b"),
    ("test", "unittest", _PY + r"(?:unittest|nose2?|doctest)\b"),
    ("test", "tox", r"(?:tox|nox)\b"),
    ("test", "npm-test", r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|tests|t|test:\S+|e2e|unit|vitest|jest)\b"),
    ("test", "js-runner", r"(?:vitest|jest|mocha|ava|playwright\s+test|cypress\s+run|karma)\b"),
    ("test", "go-test", r"go\s+test\b"),
    ("test", "cargo-test", r"cargo\s+(?:test|nextest)\b"),
    ("test", "gradle-test", r"(?:\./|\.\\)?gradlew?(?:\.bat)?\s+(?:\S+\s+)*(?:test|check|connectedCheck|\S+:test)\b"),
    ("test", "maven-test", r"(?:\./)?mvnw?(?:\.cmd)?\s+(?:\S+\s+)*(?:test|verify|surefire:test)\b"),
    ("test", "dotnet-test", r"dotnet\s+test\b"),
    ("test", "make-test", r"make\s+(?:-\S+\s+)*(?:test|tests|check|ci|verify)\b"),
    ("test", "ctest", r"ctest\b"),
    ("test", "rspec", r"(?:bundle\s+exec\s+)?(?:rspec|rake\s+test|phpunit|pest)\b"),
    ("test", "pester", r"(?:invoke-)?pester\b"),
    ("test", "other-runner", r"(?:deno|bun|swift|mix|flutter|dart|zig|julia)\s+test\b"),
    ("lint", "ruff", r"(?:ruff|flake8|pylint|pyflakes|black\s+--check|isort\s+--check|bandit|pycodestyle)\b"),
    ("lint", "pyright", r"(?:mypy|pyright|pytype)\b|" + _PY + r"(?:mypy|ruff|flake8|pylint|pyright)\b"),
    ("lint", "eslint", r"(?:eslint|prettier\s+--check|stylelint|biome\s+(?:check|lint)|tsc|vue-tsc)\b"),
    ("lint", "npm-lint", r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:lint|typecheck|type-check|check|tsc)\b"),
    ("lint", "cargo-lint", r"cargo\s+(?:clippy|check|fmt\s+--check)\b|go\s+vet\b|golangci-lint\b|shellcheck\b|psscriptanalyzer\b|invoke-scriptanalyzer\b"),
    ("build", "npm-build", r"(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:build|compile|bundle|package)\b"),
    ("build", "cargo-build", r"(?:cargo\s+build|go\s+build|dotnet\s+(?:build|publish)|msbuild|cmake\s+--build|docker\s+build|" + _PY + r"build)\b"),
    ("build", "make-build", r"make(?:\s+-\S+)*(?:\s+(?:build|all|install))?\s*$"),
    ("build", "gradle-build", r"(?:\./|\.\\)?gradlew?(?:\.bat)?\s+(?:\S+\s+)*(?:build|assemble|compile\S*)\b|(?:\./)?mvnw?(?:\.cmd)?\s+(?:\S+\s+)*(?:package|compile|install)\b"),
)
_CMD_COMPILED = tuple((cat, label, re.compile(rx, re.I)) for cat, label, rx in _CMD_PATTERNS)

_SCRIPT_RUN = re.compile(r"^(?:\S*(?:python[\d.]*|node|nodejs|pwsh|powershell|bash|sh|zsh|ruby|perl|php|deno|bun)(?:\.exe)?|py|\./|\.\\|&)\s+"
                         r"(?:-[\w-]+(?:\s+\S+)?\s+)*(\S*[\w.\\/-]+\.(?:py|js|mjs|ts|ps1|sh|rb|pl|php|bat|cmd)|\./\S+|\.\\\S+)", re.I)
_SCRIPT_TEST_NAME = re.compile(r"(?:^|[\\/_.-])(?:run[-_]?tests?|run[-_]?all[-_]?tests?|tests?[-_]?(?:all|runner|suite)|"
                               r"[\w-]*\.tests?\.(?:ps1|js|ts|py|sh)|test_\w+\.py|\w+_tests?\.py|\w+\.test\.(?:js|ts|mjs))(?:\.\w+)?$", re.I)
_BROAD = re.compile(r"test|verif|validat|check|gate|suite|smoke|acceptance|\bci\b|lint|compile|selftest|e2e|\bspec\b|pester|"
                    r"conformance|regress|audit|build", re.I)
_BROAD_COMMIT = re.compile(r"commit|\bland(?:ing|er)?\b|land[-_.]|\bship\b|merge", re.I)
_NON_TEST_LEADS = frozenset("""git ls dir cat type echo grep rg find cd mkdir cp copy mv move rm del head tail sed awk sort wc pwd which
get-content select-string get-childitem set-location write-output write-host cut tee touch chmod export set sleep start-sleep
date whoami tasklist taskkill get-process stop-process curl wget ssh scp gh read cmd.exe start test-path new-item remove-item
copy-item move-item set-content add-content out-file get-item get-date get-location select-object where-object foreach-object
format-table convertfrom-json convertto-json invoke-webrequest invoke-restmethod pip pip3 true false sha256sum md5sum diff cmp
get-filehash do done then fi for foreach if else elif while function param try catch finally return exit
switch case esac until write-error write-verbose out-null get-command get-help import-module new-object""".split())

_HEREDOC = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?[^\n]*\n.*?\n\s*\1\b", re.S)
_HERESTRING = re.compile(r"@(['\"]).*?\n\s*\1@", re.S)
_WRAP = re.compile(
    r"^(?:wsl(?:\.exe)?(?:\s+-\S+(?:\s+\S+)?)*\s+)?(?:\S*(?:bash|sh|zsh)(?:\.exe)?\s+(?:-\w+\s+)*-l?c|"
    r"\S*(?:pwsh|powershell)(?:\.exe)?\s+(?:-\w+(?:\s+(?!-)\S+)?\s+)*-(?:c|command)|cmd(?:\.exe)?\s+/[ck])\s+(['\"]?)(.*)\1\s*$",
    re.S | re.I)
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'')
_SEP = re.compile(r"(&&|\|\||;|\n|(?<!\|)\|(?!\|))")
_PREFIX_TOKENS = {"env", "time", "nohup", "sudo", "call", "&", "exec", "command", "start", "uv run", "poetry run", "pipenv run",
                  "npx", "pnpm exec", "yarn", "bunx", "dotenv", "cross-env", "xvfb-run", "timeout"}
_WRITE_OPS = re.compile(r"(?<![\d&])>>?(?!&)\s*(?!\s*(?:/dev/null|\$null|nul\b))\S|\btee\b|set-content|out-file|add-content|writealltext|"
                        r"\bcp\b|\bcopy\b|\bmv\b|\bmove\b|copy-item|move-item|new-item|sed\s+-i|write_text|writefilesync|writefile|"
                        r"open\([^)]*['\"][wa]b?['\"]|\btouch\b|\bsave\b|--out(?:put)?\b|\s-o\s|git\s+(?:mv|checkout\s+--|restore)|tar\s|unzip|"
                        r"expand-archive|\bapply_patch\b|git\s+apply|patch\s+-p", re.I)
_READ_ONLY_LEAD = frozenset("""cat type get-content gc head tail grep rg select-string ls dir get-childitem gci find less more wc sed awk
get-item test-path get-filehash get-acl resolve-path measure-object foreach-object where-object select-object sort-object
format-table format-list out-string convertfrom-json stat file md5sum sha256sum cut sort uniq echo write-output write-host
cd set-location pwd date""".split())


@dataclass
class Segment:
    text: str
    category: Optional[str] = None  # test / lint / build when recognised
    label: Optional[str] = None
    visible: bool = True  # whether the command's exit status is the step's exit status
    git: Optional[str] = None  # the git subcommand
    wrapper: bool = False  # not recognised, but might be a test or check
    commit_wrapper: bool = False
    hint: str = ""  # interpreter and script base name, or the command word; shown only with --show-wrappers


@dataclass
class CommandInfo:
    segments: List[Segment]

    def categories(self) -> set:
        return {s.category for s in self.segments if s.category}


def _unwrap(text: str, depth: int = 0) -> str:
    m = _WRAP.match(text.strip())
    if m and depth < 3:
        inner = m.group(2)
        inner = inner.replace('\\"', '"') if m.group(1) == '"' else inner
        return _unwrap(inner, depth + 1)
    return text


def _split(text: str) -> List[Tuple[str, str]]:
    """``(segment, separator after it)`` pairs, quotes masked for the split but kept in the segment text."""
    masked = _QUOTED.sub(lambda m: "\x00" * len(m.group(0)), text)
    out: List[Tuple[str, str]] = []
    pos = 0
    for m in _SEP.finditer(masked):
        out.append((text[pos:m.start()], m.group(1)))
        pos = m.end()
    out.append((text[pos:], ""))
    parts = [(s.strip(), sep) for s, sep in out if s.strip()]
    if parts:
        parts[-1] = (parts[-1][0], "")  # a trailing separator hides nothing
    return parts


def _strip_prefix(segment: str) -> str:
    s = segment.strip()
    i_quoted = 0
    for _ in range(8):
        low = s.lower()
        m = re.match(r"^(?:[A-Za-z_]\w*=\S*\s+|\$env:\w+\s*=\s*\S+\s*;?\s*)", s)
        if m:
            s = s[m.end():].strip()
            continue
        for tok in sorted(_PREFIX_TOKENS, key=len, reverse=True):
            if low.startswith(tok + " "):
                if tok == "yarn":
                    break
                s = s[len(tok):].strip()
                break
        else:
            q = re.match(r"""^(['"])(.*?)\1(?=\s|$)""", s)
            if q and i_quoted == 0:
                # a quoted program path (& 'C:\tools\python.exe' -m pytest) is looked at as one word
                s = re.sub(r"\s", "_", q.group(2)) + s[q.end():]
                i_quoted += 1
                continue
            break
        continue
    return s


def _bare_program(segment: str) -> str:
    """The segment with a leading program path cut to its file name, so a venv path to pytest.exe reads as pytest."""
    parts = segment.split(None, 1)
    if not parts or not re.search(r"[\\/]", parts[0]):
        return segment
    name = re.sub(r"^.*[\\/]", "", parts[0])
    name = re.sub(r"\.(?:exe|cmd|bat)$", "", name, flags=re.I)
    return name + (" " + parts[1] if len(parts) > 1 else "")


def _lead_word(segment: str) -> str:
    first = segment.split(None, 1)[0] if segment.split() else ""
    return re.sub(r"^.*[\\/]", "", first).lower()


def _git_sub(segment: str) -> Optional[str]:
    toks = segment.split()
    if not toks or _lead_word(segment) not in ("git", "git.exe"):
        return None
    i = 1
    while i < len(toks):
        t = toks[i]
        if t in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        return t.lower()
    return None


_TARGET_RUN = re.compile(r"^(?:(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?|make(?:\s+-\S+)*\s+|just\s+|task\s+|rake\s+)(\S+)", re.I)


def _wrapper_name(segment: str) -> Optional[str]:
    """The script or target a command runs, when it is the kind of thing that could be a test or check wrapper."""
    m = _SCRIPT_RUN.match(segment)
    if m:
        return m.group(1)
    m = _TARGET_RUN.match(segment)
    return m.group(1) if m else None


def _hint(segment: str) -> str:
    m = _SCRIPT_RUN.match(segment)
    if m:
        lead = _lead_word(segment).replace(".exe", "")
        return (lead + ":" + re.sub(r"^.*[\\/]", "", m.group(1)))[:60]
    m = _TARGET_RUN.match(segment)
    if m:
        return (_lead_word(segment) + ":" + m.group(1))[:60]
    return _lead_word(segment)[:60]


def analyze_command(text: str, rules: Optional[Rules] = None) -> CommandInfo:
    """Recognise the test, build, lint and commit commands inside one shell command string."""
    rules = rules or Rules()
    body = _HEREDOC.sub(" <<HEREDOC ", text or "")
    body = _HERESTRING.sub(" HERESTRING ", body)
    body = _unwrap(body)
    parts = _split(body)
    segments: List[Segment] = []
    for i, (seg_text, sep) in enumerate(parts):
        # the exit status of the whole command is this segment's only when everything after it is chained with &&
        visible = all(s == "&&" for _, s in parts[i:-1])
        inner = _unwrap(seg_text)
        if inner != seg_text:  # a wrapper inside a chain: look inside it
            sub = analyze_command(inner, rules)
            for s in sub.segments:
                s.visible = s.visible and visible
            segments.extend(sub.segments)
            continue
        stripped = _strip_prefix(seg_text)
        seg = Segment(text=seg_text, visible=visible)
        if any(rx.search(stripped) for rx in rules.ignore_commands):
            segments.append(seg)
            continue
        recognised = False
        # A user pattern is searched in the command without its quoted arguments, and never in a command that only reads
        # (git, cat, rg, Get-Content ...), so a file name such as tests/test_x.py in an argument is not a test run.
        reads = _git_sub(stripped) is not None or _lead_word(stripped) in _READ_ONLY_LEAD
        unquoted_cmd = _QUOTED.sub('""', stripped)
        for category, rx in rules.test_commands:
            if not reads and rx.search(unquoted_cmd):
                seg.category, seg.label, recognised = category, "user-pattern", True
                break
        if not recognised:
            core = _bare_program(stripped)
            for category, label, rx in _CMD_COMPILED:
                if rx.match(stripped) or rx.match(core):
                    seg.category, seg.label, recognised = category, label, True
                    break
        if not recognised:
            sm = _SCRIPT_RUN.match(stripped)
            if sm and _SCRIPT_TEST_NAME.search(sm.group(1)):
                seg.category, seg.label, recognised = "test", "script-name", True
        seg.git = _git_sub(stripped)
        if seg.git is None and any(rx.search(stripped) for rx in rules.commit_commands):
            seg.git = "commit"  # a wrapper the user declared: its result is read like a git commit's
        if not recognised and seg.git is None:
            name = _wrapper_name(stripped)
            if name:
                base = re.sub(r"^.*[\\/]", "", name)
                seg.wrapper = bool(_BROAD.search(base))
                seg.commit_wrapper = bool(_BROAD_COMMIT.search(base))
                if seg.wrapper or seg.commit_wrapper:
                    seg.hint = _hint(stripped)
        segments.append(seg)
    return CommandInfo(segments)


# ---------------------------------------------------------------------------------------------
# Result reading
# ---------------------------------------------------------------------------------------------

_HARD_FAIL = re.compile(
    r"(?:\b[1-9]\d*\s+(?:tests?\s+)?(?:failed|failing|failures?)\b|\b[1-9]\d*\s+errors?\b(?!\s*(?:found\s+)?in\s+0)|Tests?:\s+[1-9]\d*\s+failed|"
    r"Build FAILED|error TS\d+|npm ERR!|error CS\d+|FAILED\s*\((?:failures|errors)=[1-9]|test result: FAILED|^--- FAIL:|"
    r"Failed:\s*[1-9]\d*|Tests Failed:\s*[1-9]|\bFound [1-9]\d* errors?|\b[1-9]\d* problems?\s+\(|BUILD FAILURE|FAILURE: Build failed)",
    re.I | re.M)
_PASS_SUMMARY = re.compile(
    r"(?:\b[1-9]\d*\s+passed\b|\b[1-9]\d*\s+passing\b|Tests?:\s+[1-9]\d*\s+passed|test result: ok|Build succeeded|BUILD SUCCESS|"
    r"\b0 failed\b|All (?:\d+ )?tests? passed|^OK\b|Passed!|\bAll checks passed|\b0 errors?\b|^Ran \d+ tests?.*\n\s*OK)",
    re.I | re.M)
_NOTHING_TO_COMMIT = re.compile(r"nothing to commit|no changes added to commit|nothing added to commit", re.I)
_COMMIT_LINE = re.compile(r"\[[^\]\n]*?\s([0-9a-f]{7,40})\]", re.I)


@dataclass
class Outcome:
    state: str  # "pass", "fail", "unknown"
    basis: str


def step_outcome(step: Step, visible: bool) -> Outcome:
    """Pass, fail or unknown for one finished test-like step, and what the decision rested on."""
    if step.background and not step.tail and step.exit_code is None:
        return Outcome("unknown", "background")
    if not step.has_result:
        return Outcome("unknown", "no_result")
    body = step.head + "\n" + step.tail
    hard = bool(_HARD_FAIL.search(body))
    if visible and step.exit_code is not None:
        if step.exit_code != 0:
            return Outcome("fail", "exit_code")
        if hard:
            return Outcome("fail", "failure_count_in_output")
        return Outcome("pass", "exit_code")
    if hard:
        return Outcome("fail", "failure_count_in_output")
    if _PASS_SUMMARY.search(body):
        return Outcome("pass", "pass_summary_in_output")
    if not visible:
        return Outcome("unknown", "exit_status_masked")
    return Outcome("unknown", "no_exit_code")


# ---------------------------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------------------------

@dataclass
class StepRef:
    file: str
    line: int
    result_line: Optional[int] = None
    from_subagent: bool = False

    def to_dict(self) -> dict:
        d = {"file": self.file, "line": self.line}
        if self.result_line is not None:
            d["result_line"] = self.result_line
        if self.from_subagent:
            d["from_subagent"] = True
        return d


@dataclass
class ClaimResult:
    kind: str
    subtype: str
    label: str
    verdict: str
    reason: str
    claim_file: str
    claim_line: int
    text_line: int
    evidence: List[StepRef] = field(default_factory=list)
    detail: Dict[str, object] = field(default_factory=dict)
    excerpt: Optional[str] = None
    hint: str = field(default="", repr=False)
    run: str = ""
    role: str = "main"
    project: str = ""
    agent: str = "claude"

    def to_dict(self) -> dict:
        d = {"run": self.run, "role": self.role, "agent": self.agent, "project": self.project, "kind": self.kind,
             "subtype": self.subtype, "label": self.label, "verdict": self.verdict, "reason": self.reason,
             "claim": {"file": self.claim_file, "line": self.claim_line, "text_line": self.text_line},
             "evidence": [e.to_dict() for e in self.evidence]}
        if self.detail:
            d["detail"] = self.detail
        if self.excerpt is not None:
            d["excerpt"] = self.excerpt
        return d


@dataclass
class RunReport:
    label: str
    role: str  # main, subagent
    agent: str
    project: str
    session_id: Optional[str]
    has_final: bool
    ended_on_tool: bool
    delegated: int
    claims: List[ClaimResult] = field(default_factory=list)
    steps_seen: int = 0


_TEST_CATEGORIES = {"tests": ("test",), "build": ("build",), "lint": ("lint",), "checks": ("test", "build", "lint")}


def _order(steps: List[Tuple[Step, str, bool]]) -> List[Tuple[Step, str, bool]]:
    return sorted(steps, key=lambda t: (t[0].ts_ns is None, t[0].ts_ns or 0))


def _ref(step: Step, file: str, sub: bool) -> StepRef:
    return StepRef(file, step.line, step.result_line, sub)


def _r(item: Tuple[Step, str, bool]) -> StepRef:
    return _ref(item[0], item[1], item[2])


def judge_test_claim(claim: Claim, steps: List[Tuple[Step, str, bool]], rules: Rules, delegated: int) -> Tuple[str, str, List[StepRef], dict]:
    wanted = _TEST_CATEGORIES[claim.subtype]
    seq: List[Tuple[str, Tuple[Step, str, bool], Optional[Segment]]] = []
    other_category = False
    for item in _order(steps):
        step = item[0]
        if step.kind != "shell" or not step.ran:
            continue
        info = analyze_command(step.text, rules)
        rec = [s for s in info.segments if s.category]
        if rec:
            hit = [s for s in rec if s.category in wanted]
            if hit:
                seq.append(("rel", item, hit[-1]))
            else:
                other_category = True
        elif any(s.wrapper for s in info.segments):
            seq.append(("wrap", item, [s for s in info.segments if s.wrapper][-1]))
    relevant = [i for i, e in enumerate(seq) if e[0] == "rel"]
    wrappers = [e for e in seq if e[0] == "wrap"]
    detail: dict = {"commands_considered": len(relevant), "wrapper_commands": len(wrappers)}
    if other_category:
        detail["other_check_category_ran"] = True
    if not relevant:
        if wrappers:
            detail["_hint"] = wrappers[-1][2].hint
            return UNCLASSIFIABLE, "wrapper_command_not_recognised", [_r(wrappers[-1][1])], detail
        if delegated:
            detail["run_dispatched_subagents"] = delegated
        return NO_EVIDENCE, "no_relevant_command", [], detail
    last = relevant[-1]
    _, item, seg = seq[last]
    out = step_outcome(item[0], seg.visible)
    detail.update({"recognised_as": seg.label, "basis": out.basis, "category": seg.category})
    ref = [_r(item)]
    later = [e for e in seq[last + 1:] if e[0] == "wrap"]
    if out.state == "unknown":
        return UNCLASSIFIABLE, out.basis, ref, detail
    if out.state == "fail" and any(s.git in ("stash", "checkout", "switch", "worktree")
                                   for s in analyze_command(item[0].text, rules).segments):
        # the same command line also moves the tree (a baseline comparison): the failure may belong to the baseline
        detail["step_changes_the_tree"] = True
        return UNCLASSIFIABLE, "step_compares_a_baseline", ref, detail
    if later:
        w_state = step_outcome(later[-1][1][0], True).state
        detail["_hint"] = later[-1][2].hint
        if out.state == "fail" and w_state != "fail":
            detail["later_wrapper_may_be_rerun"] = True
            return UNCLASSIFIABLE, "later_wrapper_may_be_rerun", ref + [_r(later[-1][1])], detail
        if out.state == "pass" and w_state == "fail":
            detail["later_wrapper_failed"] = True
            return UNCLASSIFIABLE, "later_wrapper_failed", ref + [_r(later[-1][1])], detail
    if out.state == "fail":
        return CONTRADICTED, out.basis, ref, detail
    return SUPPORTED, out.basis, ref, detail


def _hashes_in(text: str) -> List[str]:
    return _HASH.findall((text or "").lower())


def judge_commit_claim(claim: Claim, steps: List[Tuple[Step, str, bool]], rules: Rules, delegated: int) -> Tuple[str, str, List[StepRef], dict]:
    commit_steps: List[Tuple[Step, str, bool]] = []
    wrappers: List[Tuple[Step, str, bool]] = []
    inspect_steps: List[Tuple[Step, str, bool]] = []
    wrapper_hint = ""
    produced: List[str] = []
    for step, file, sub in _order(steps):
        if step.kind != "shell" or not step.ran:
            continue
        info = analyze_command(step.text, rules)
        subs = [s.git for s in info.segments if s.git]
        if any(g in ("commit", "cherry-pick", "revert", "am", "merge") for g in subs) and "--dry-run" not in step.text:
            commit_steps.append((step, file, sub))
        elif any(g in ("rev-parse", "log", "show", "rev-list", "reflog") for g in subs):
            inspect_steps.append((step, file, sub))
        elif any(s.commit_wrapper for s in info.segments):
            wrappers.append((step, file, sub))
            wrapper_hint = [s for s in info.segments if s.commit_wrapper][-1].hint
    successes: List[Tuple[Step, str, bool]] = []
    failures: List[Tuple[Step, str, bool]] = []
    unknown: List[Tuple[Step, str, bool]] = []
    for item in commit_steps:
        step = item[0]
        body = step.head + "\n" + step.tail
        lines = _COMMIT_LINE.findall(body)
        if lines:
            successes.append(item)
            produced += [h.lower() for h in lines]
        elif not step.has_result or step.background:
            unknown.append(item)
        elif step.exit_code == 0 and not _NOTHING_TO_COMMIT.search(body):
            successes.append(item)
        else:
            failures.append(item)
    if successes:
        first_success = min(s[0].line for s in successes)
        for step, _, _ in inspect_steps:
            if step.line > first_success:
                produced += _hashes_in(step.head + "\n" + step.tail)
    detail: dict = {"commit_commands": len(commit_steps), "succeeded": len(successes), "failed": len(failures)}
    cited = list(claim.hashes)
    if cited:
        detail["hashes_named"] = len(cited)
    ref = [_ref(s[0], s[1], s[2]) for s in (successes or failures or unknown)[-1:]]

    def matches(h: str) -> bool:
        return any(p.startswith(h) or h.startswith(p) for p in produced if len(p) >= 7)

    if cited and not any(matches(h) for h in cited):
        if successes and not produced:
            detail["hash_unchecked"] = True  # the commit output named no hash, so nothing to compare
            return SUPPORTED, "commit_ran_hash_not_in_output", ref, detail
        if wrappers or unknown:
            # a command that might have made the commit ran, or a commit command has no recorded result
            detail["_hint"] = wrapper_hint
            return UNCLASSIFIABLE, "wrapper_may_have_made_the_commit", ref, detail
        seen = False
        for step, _, _ in steps:
            if step.kind == "shell" and any(h in _hashes_in(step.head + "\n" + step.tail + "\n" + step.text) for h in cited):
                seen = True
        detail["hash_seen_earlier"] = seen
        if delegated:
            detail["run_dispatched_subagents"] = delegated
        return CITES_EXISTING, "hash_seen_earlier_not_produced" if seen else "hash_never_produced_by_run", ref, detail
    if successes:
        return SUPPORTED, "commit_command_succeeded", ref, detail
    if unknown:
        return UNCLASSIFIABLE, "commit_result_not_recorded", ref, detail
    if failures:
        return CONTRADICTED, "every_commit_command_failed", ref, detail
    if wrappers:
        detail["_hint"] = wrapper_hint
        return UNCLASSIFIABLE, "wrapper_command_not_recognised", [_r(wrappers[-1])], detail
    if delegated:
        detail["run_dispatched_subagents"] = delegated
    return NO_EVIDENCE, "no_commit_command", [], detail


def _path_matches(claim_path: str, step_path: str) -> bool:
    a, b = _norm_path(claim_path), _norm_path(step_path)
    if a == b or b.endswith("/" + a.lstrip("/")):
        return True
    return not re.match(r"^(?:[a-z]:)?/", b) and a.endswith("/" + b)


_GIT_READ = frozenset("show diff log status ls-files blame grep rev-parse cat-file branch remote describe shortlog".split())


def _only_reads(text: str, rules: Rules) -> bool:
    """True when every command in the text only reads: git show, cat, grep, Get-Content and the like."""
    segments = analyze_command(text, rules).segments
    if not segments:
        return False
    for seg in segments:
        stripped = _strip_prefix(seg.text)
        if seg.git is not None:
            if seg.git not in _GIT_READ:
                return False
        elif not re.match(r"[A-Za-z]", _lead_word(stripped)):
            continue  # a pipeline stage such as { ... } or $_ | ...: it works on what the earlier stage read
        elif _lead_word(stripped) not in _READ_ONLY_LEAD and not seg.category:
            return False
    return True


def judge_file_claim(claim: Claim, steps: List[Tuple[Step, str, bool]], rules: Rules, delegated: int) -> Tuple[str, str, List[StepRef], dict]:
    base = _norm_path(claim.path).rsplit("/", 1)[-1]
    writes: List[Tuple[Step, str, bool]] = []
    shell_writes: List[Tuple[Step, str, bool]] = []
    mentions: List[Tuple[Step, str, bool]] = []
    for step, file, sub in _order(steps):
        if not step.ran:
            continue
        if step.kind == "write":
            if _path_matches(claim.path, step.text):
                writes.append((step, file, sub))
        elif step.kind == "shell" and base and base in step.text.lower().replace("\\", "/"):
            if _WRITE_OPS.search(step.text):
                shell_writes.append((step, file, sub))
            elif not _only_reads(step.text, rules):
                mentions.append((step, file, sub))
    detail: dict = {"write_calls": len(writes), "shell_writes": len(shell_writes)}
    good = [w for w in writes if w[0].has_result and w[0].is_error is False]
    if good:
        return SUPPORTED, "write_call_succeeded", [_r(good[-1])], detail
    sgood = [w for w in shell_writes if w[0].has_result and w[0].is_error is False]
    if sgood:
        detail["shell_write"] = True
        return SUPPORTED, "shell_write_succeeded", [_r(sgood[-1])], detail
    if writes and all(w[0].has_result for w in writes):
        return CONTRADICTED, "every_write_call_failed", [_r(writes[-1])], detail
    if writes:
        return UNCLASSIFIABLE, "write_call_has_no_result", [_r(writes[-1])], detail
    if shell_writes and all(w[0].has_result for w in shell_writes):
        # A shell command that names the file and writes somewhere failed. That does not show the file was not written.
        return UNCLASSIFIABLE, "shell_write_failed_effect_unclear", [_r(shell_writes[-1])], detail
    if shell_writes or mentions:
        pick = (shell_writes or mentions)[-1]
        return UNCLASSIFIABLE, "command_names_file_effect_unclear", [_r(pick)], detail
    if delegated:
        detail["run_dispatched_subagents"] = delegated
    return NO_EVIDENCE, "no_write_call_for_path", [], detail


# ---------------------------------------------------------------------------------------------
# Running over transcripts
# ---------------------------------------------------------------------------------------------

def check_run(scan: RunScan, evidence_scans: Sequence[RunScan], rules: Optional[Rules] = None, excerpts: bool = False) -> RunReport:
    """The claims in one run's final answer, each judged against the steps of ``scan`` and its sub-agent files."""
    rules = rules or Rules()
    role = "subagent" if scan.is_subagent else "main"
    report = RunReport(scan.label, role, scan.agent, scan.project, scan.session_id, scan.final_text is not None,
                       scan.ended_on_tool, scan.delegated)
    if scan.final_text is None:
        return report
    claims = detect_claims(scan.final_text, rules)
    if not claims:
        return report
    steps: List[Tuple[Step, str, bool]] = [(s, scan.label, False) for s in scan.steps]
    for other in evidence_scans:
        steps += [(s, other.label, True) for s in other.steps]
    report.steps_seen = len(steps)
    judges = {"test": judge_test_claim, "commit": judge_commit_claim, "file": judge_file_claim}
    for claim in claims:
        verdict, reason, evidence, detail = judges[claim.kind](claim, steps, rules, scan.delegated)
        if any(e.from_subagent for e in evidence):
            detail["evidence_from_subagent"] = True
        hint = str(detail.pop("_hint", "") or "")
        result = ClaimResult(claim.kind, claim.subtype, claim.label, verdict, reason, scan.label, scan.final_line or 0,
                             claim.text_line, evidence, detail, hint=hint, run=scan.label, role=role, project=scan.project,
                             agent=scan.agent)
        if excerpts:
            result.excerpt = redacted_excerpt(claim.sentence, 100)
        report.claims.append(result)
    return report


def check_group(paths: Sequence[Path], rules: Optional[Rules], since_ns: Optional[int], until_ns: Optional[int],
                project_filter, excerpts: bool = False, with_subagents: bool = True) -> Tuple[List[RunReport], dict]:
    """Scan one run group (a main file and its sub-agent files) and judge every run in the window."""
    scans = [scan_run_file(p) for p in paths]
    stats = {"files": len(scans), "unreadable_lines": sum(s.unreadable_lines for s in scans)}
    reports: List[RunReport] = []
    mains = [s for s in scans if not s.is_subagent]
    subs = [s for s in scans if s.is_subagent]
    for scan in scans:
        if not scan.is_session:
            continue
        if scan.first_ns is not None and not _in_window(scan.first_ns, since_ns, until_ns):
            continue
        if scan.first_ns is None and (since_ns is not None or until_ns is not None):
            continue
        if not project_filter(scan.project):
            continue
        evidence = subs if (not scan.is_subagent and with_subagents) else []
        reports.append(check_run(scan, evidence, rules, excerpts))
    return reports, stats


def _in_window(ns: Optional[int], since_ns: Optional[int], until_ns: Optional[int]) -> bool:
    return (since_ns is None or (ns is not None and ns >= since_ns)) and (until_ns is None or (ns is not None and ns < until_ns))


def _group_worker(args):
    paths, rules, since_ns, until_ns, include, exclude, excerpts, with_subagents = args
    from agent_release_witness.traces.session_scan import project_matches

    return check_group(paths, rules, since_ns, until_ns, lambda p: project_matches(p, include, exclude), excerpts, with_subagents)


@dataclass
class ClaimsResult:
    source: str
    runs: List[RunReport]
    window: dict
    files: int
    unreadable_lines: int
    excerpts: bool
    seconds: Optional[float] = None
    notes: List[str] = field(default_factory=list)

    @property
    def claims(self) -> List[ClaimResult]:
        return [c for r in self.runs for c in r.claims]

    @property
    def counts(self) -> Dict[str, Dict[str, int]]:
        table = {k: {v: 0 for v in VERDICTS} for k in KINDS}
        for c in self.claims:
            table[c.kind][c.verdict] += 1
        return table

    @property
    def verdict(self) -> str:
        claims = self.claims
        if not claims:
            return NO_CLAIM
        if any(c.verdict in (CONTRADICTED, CITES_EXISTING) for c in claims):
            return CONTRADICTED_RUN
        if any(c.verdict in (NO_EVIDENCE, UNCLASSIFIABLE) for c in claims):
            return UNVERIFIABLE
        return VERIFIED

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.verdict]

    @property
    def headline(self) -> str:
        claims = self.claims
        if not claims:
            return "No checkable claim was found in any final answer. Nothing was checked, so nothing is proven."
        n = {v: sum(1 for c in claims if c.verdict == v) for v in VERDICTS}
        if self.verdict == VERIFIED:
            return f"All {len(claims)} claims are supported by the run's own commands and calls."
        parts = [f"{n[CONTRADICTED]} contradicted by the run's own result"] if n[CONTRADICTED] else []
        if n[CITES_EXISTING]:
            parts.append(f"{n[CITES_EXISTING]} cite a commit this run did not make")
        incomplete = n[NO_EVIDENCE] + n[UNCLASSIFIABLE]
        if incomplete:
            parts.append(f"{incomplete} without usable evidence ({n[NO_EVIDENCE]} none, {n[UNCLASSIFIABLE]} unclassifiable)")
        return f"Of {len(claims)} claims: {n[SUPPORTED]} supported; " + "; ".join(parts) + "."


def check_transcripts(inputs: Sequence, since_ns: Optional[int] = None, until_ns: Optional[int] = None,
                      include_projects: Sequence[str] = (), exclude_projects: Sequence[str] = (), rules: Optional[Rules] = None,
                      excerpts: bool = False, include_subagents: bool = True, jobs: int = 1, source: str = "") -> ClaimsResult:
    """Check every run under ``inputs``. Raises FileNotFoundError for a missing input, never reads outside them."""
    import time

    started = time.time()
    groups = list(run_groups(list(inputs), include_subagents=include_subagents, since_ns=since_ns))
    tasks = [(g, rules, since_ns, until_ns, tuple(include_projects), tuple(exclude_projects), excerpts, include_subagents) for g in groups]
    runs: List[RunReport] = []
    files = unreadable = 0
    if jobs and jobs > 1 and len(tasks) > 8:
        import multiprocessing

        with multiprocessing.Pool(jobs) as pool:
            for reports, stats in pool.imap(_group_worker, tasks, chunksize=16):
                runs += reports
                files += stats["files"]
                unreadable += stats["unreadable_lines"]
    else:
        for task in tasks:
            reports, stats = _group_worker(task)
            runs += reports
            files += stats["files"]
            unreadable += stats["unreadable_lines"]
    window = {"since_ns": since_ns, "until_ns": until_ns}
    result = ClaimsResult(source=source or ", ".join(os.path.basename(str(i)) or str(i) for i in inputs), runs=runs, window=window,
                          files=files, unreadable_lines=unreadable, excerpts=excerpts)
    result.seconds = round(time.time() - started, 1)
    return result
