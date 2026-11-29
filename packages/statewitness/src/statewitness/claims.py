# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Check an agent's claims after the fact, against the state as it is now.

``check`` needs a snapshot from before the run. ``verify`` does not: it takes a list of
claims ("this commit exists in this repo", "this file exists", "this command exits 0") and
looks. Each claim gets one of four answers.

* ``TRUE``                   the state shows what the claim says.
* ``FALSE``                  the state was read and it does not.
* ``CANNOT_CHECK``           the probe could not run (repo missing, path unreadable, time out,
                             command not allowed to run). Never reported as FALSE.
* ``TRUE_BUT_NOT_THIS_RUN``  a commit claim that is true, but the commit was made outside the
                             run's own time window, so this run did not make it.

Claims are plain data. Nothing is run unless the claim is a command claim and the caller
passed ``run_commands``. The text of a command's output is never kept; only whether it matched.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path as FsPath
from typing import Any, Optional

from .paths import MISSING, value_matches
from .probes import ProbeError, _probe_http, _probe_sqlite
from .spec import SpecError

TRUE = "TRUE"
FALSE = "FALSE"
CANNOT_CHECK = "CANNOT_CHECK"
NOT_THIS_RUN = "TRUE_BUT_NOT_THIS_RUN"
RESULTS = (TRUE, FALSE, CANNOT_CHECK, NOT_THIS_RUN)

VERIFIED = "VERIFIED"
FALSE_CLAIMS = "FALSE_CLAIMS"
UNVERIFIABLE = "UNVERIFIABLE"
EXIT_CODES = {VERIFIED: 0, FALSE_CLAIMS: 1, UNVERIFIABLE: 3}

KINDS = ("commit", "file", "command", "sqlite", "http")
COMMON_KEYS = {"id"}
KIND_KEYS = {
    "commit": {"commit", "repo", "within_run", "from", "to", "date"},
    "file": {"file", "exists", "sha256", "contains", "anchor"},
    "command": {"command", "exit_code", "stdout_contains", "stdout_regex", "cwd", "timeout", "recorded_exit_code"},
    "sqlite": {"sqlite", "query", "equals", "timeout"},
    "http": {"http", "status", "body_contains", "timeout", "headers"},
}
TOP_KEYS = {"statewitness_claims", "name", "description", "run", "claims"}
RECEIPT_KEYS = {"statewitness_receipt", "task", "repo", "commit", "commits", "files_written", "tests",
                "started_at", "finished_at"}
GIT_TIMEOUT = 20.0
COMMAND_TIMEOUT = 120.0
MAX_READ = 50_000_000  # largest file read for a text or hash check
_HEX = re.compile(r"[0-9a-fA-F]{7,40}\Z")


@dataclass
class Claim:
    index: int
    id: str
    kind: str
    params: dict


@dataclass
class ClaimResult:
    id: str
    kind: str
    subject: str
    result: str
    reason: str
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "subject": self.subject, "result": self.result,
                "reason": self.reason, "detail": self.detail}


@dataclass
class Window:
    start: Optional[datetime] = None
    end: Optional[datetime] = None

    def present(self) -> bool:
        return self.start is not None or self.end is not None

    def to_dict(self) -> dict:
        return {"from": self.start.isoformat() if self.start else None, "to": self.end.isoformat() if self.end else None}

    def contains(self, moment: datetime) -> bool:
        return (self.start is None or moment >= self.start) and (self.end is None or moment <= self.end)


@dataclass
class VerifyResult:
    source: str
    claims: list
    window: Window
    checked_at: str
    commands_allowed: bool
    root: str = ""

    @property
    def counts(self) -> dict:
        return {name: sum(1 for c in self.claims if c.result == name) for name in RESULTS}

    @property
    def verdict(self) -> str:
        counts = self.counts
        if counts[FALSE] or counts[NOT_THIS_RUN]:
            return FALSE_CLAIMS
        if counts[CANNOT_CHECK]:
            return UNVERIFIABLE
        return VERIFIED

    @property
    def exit_code(self) -> int:
        return EXIT_CODES[self.verdict]

    @property
    def headline(self) -> str:
        counts = self.counts
        total = len(self.claims)
        if self.verdict == VERIFIED:
            return f"All {total} claim{'s' if total != 1 else ''} checked out against the current state."
        if self.verdict == FALSE_CLAIMS:
            bad = counts[FALSE] + counts[NOT_THIS_RUN]
            text = f"{bad} of {total} claim{'s' if total != 1 else ''} not true of the current state"
            if counts[NOT_THIS_RUN]:
                text += f" ({counts[NOT_THIS_RUN]} real but not made by this run)"
            if counts[CANNOT_CHECK]:
                text += f"; {counts[CANNOT_CHECK]} could not be checked"
            return text + "."
        return f"{counts[CANNOT_CHECK]} of {total} claims could not be checked; the rest are true. Nothing is proven for those."

    def to_dict(self) -> dict:
        return {"statewitness_verify": 1, "schema_version": 1, "tool": "statewitness", "verdict": self.verdict,
                "exit_code": self.exit_code, "headline": self.headline, "source": self.source,
                "checked_at": self.checked_at, "run_window": self.window.to_dict(),
                "commands_allowed": self.commands_allowed, "counts": self.counts,
                "claims": [c.to_dict() for c in self.claims]}


# ------------------------------------------------------------------ loading

def parse_time(value: Any) -> Optional[datetime]:
    """An ISO 8601 time (``Z`` allowed) or a date or datetime, as an aware UTC datetime. None when unusable."""
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, date):
        stamp = datetime(value.year, value.month, value.day)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            stamp = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def _read_document(source: FsPath) -> Any:
    try:
        text = source.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SpecError(f"cannot read {source}: {exc.strerror or exc}") from exc
    except UnicodeDecodeError:
        raise SpecError(f"{source} is not UTF-8 text") from None
    try:
        if source.suffix.lower() == ".json":
            return json.loads(text)
        import yaml

        return yaml.safe_load(text)
    except Exception as exc:  # yaml.YAMLError or ValueError
        raise SpecError(f"cannot parse {source}: {exc}") from exc


def _window(data: Any, where: str, errors: list) -> Window:
    if data is None:
        return Window()
    if not isinstance(data, dict) or set(data) - {"from", "to"}:
        errors.append(f"{where}: must be a mapping with only `from` and `to`")
        return Window()
    out = []
    for key in ("from", "to"):
        raw = data.get(key)
        stamp = parse_time(raw)
        if raw is not None and stamp is None:
            errors.append(f"{where}.{key}: not a time such as 2026-11-10T09:00:00Z")
        out.append(stamp)
    if out[0] and out[1] and out[1] < out[0]:
        errors.append(f"{where}: `to` is before `from`")
    return Window(out[0], out[1])


def _check_claim(index: int, raw: Any, errors: list) -> Optional[Claim]:
    where = f"claims[{index}]"
    if not isinstance(raw, dict):
        errors.append(f"{where}: must be a mapping")
        return None
    kinds = [k for k in KINDS if k in raw]
    if len(kinds) != 1:
        errors.append(f"{where}: needs exactly one of: {', '.join(KINDS)}")
        return None
    kind = kinds[0]
    unknown = set(raw) - COMMON_KEYS - KIND_KEYS[kind]
    if unknown:
        errors.append(f"{where}: unknown key(s) for a {kind} claim: {', '.join(sorted(map(str, unknown)))}")
    claim_id = str(raw.get("id") or f"c{index + 1}")
    if kind == "commit":
        if not isinstance(raw["commit"], str) or not _HEX.match(raw["commit"].strip()):
            errors.append(f"{where}: `commit` must be 7 to 40 hex characters")
        if not isinstance(raw.get("repo"), str) or not raw.get("repo"):
            errors.append(f"{where}: a commit claim needs `repo`")
        if raw.get("date", "committer") not in ("committer", "author"):
            errors.append(f"{where}: `date` must be committer or author")
        if "from" in raw or "to" in raw:
            _window({k: raw[k] for k in ("from", "to") if k in raw}, where, errors)
    elif kind == "file":
        if not isinstance(raw["file"], str) or not raw["file"]:
            errors.append(f"{where}: `file` must be a path")
        if "exists" in raw and not isinstance(raw["exists"], bool):
            errors.append(f"{where}: `exists` must be true or false")
        if raw.get("exists") is False and ("sha256" in raw or "contains" in raw):
            errors.append(f"{where}: `sha256` and `contains` need a file that exists")
    elif kind == "command":
        cmd = raw["command"]
        if not (isinstance(cmd, str) and cmd.strip()) and not (isinstance(cmd, list) and cmd and all(isinstance(c, (str, int)) for c in cmd)):
            errors.append(f"{where}: `command` must be a string or a list of arguments")
        for key in ("exit_code", "recorded_exit_code"):
            if key in raw and (isinstance(raw[key], bool) or not isinstance(raw[key], int)):
                errors.append(f"{where}: `{key}` must be an integer")
        if "stdout_regex" in raw:
            try:
                re.compile(str(raw["stdout_regex"]))
            except re.error:
                errors.append(f"{where}: `stdout_regex` is not a valid regular expression")
    elif kind == "sqlite":
        if not isinstance(raw["sqlite"], str) or not raw["sqlite"]:
            errors.append(f"{where}: `sqlite` must be a database path")
        if not isinstance(raw.get("query"), str) or "equals" not in raw:
            errors.append(f"{where}: a sqlite claim needs `query` (first column of the first row is compared) and `equals`")
    elif kind == "http":
        if not isinstance(raw["http"], str) or not raw["http"].startswith(("http://", "https://")):
            errors.append(f"{where}: `http` must be an http or https URL")
    return Claim(index, claim_id, kind, {k: v for k, v in raw.items() if k not in COMMON_KEYS})


def _finish(claims: list, window: Window, errors: list) -> None:
    seen = set()
    for claim in claims:
        if claim.id in seen:
            errors.append(f"claim id {claim.id!r} is used twice")
        seen.add(claim.id)
        if claim.kind == "commit" and claim.params.get("within_run"):
            own = Window(parse_time(claim.params.get("from")), parse_time(claim.params.get("to")))
            if not window.present() and not own.present():
                errors.append(f"claim {claim.id}: `within_run` needs a run window (`run: {{from, to}}`) in the claims file or on the claim")
    if not claims:
        errors.append("there are no claims to check; nothing is not a pass")
    if errors:
        raise SpecError("claims file is not valid:\n  " + "\n  ".join(errors))


def load_claims(path: Any) -> tuple:
    """Read a claims file. Returns ``(claims, run_window, name)``. Raises SpecError listing every problem."""
    source = FsPath(path)
    data = _read_document(source)
    errors: list = []
    if not isinstance(data, dict):
        raise SpecError(f"{source}: a claims file is a mapping with a `claims` list")
    unknown = set(data) - TOP_KEYS
    if unknown:
        errors.append(f"unknown top-level key(s): {', '.join(sorted(map(str, unknown)))}")
    raw = data.get("claims")
    if not isinstance(raw, list):
        errors.append("`claims` must be a list")
        raw = []
    window = _window(data.get("run"), "run", errors)
    claims = [c for c in (_check_claim(i, item, errors) for i, item in enumerate(raw)) if c is not None]
    _finish(claims, window, errors)
    return claims, window, str(data.get("name") or source.stem)


def load_receipt(path: Any) -> tuple:
    """Read a receipt a worker wrote at the end of a run and turn it into claims."""
    source = FsPath(path)
    data = _read_document(source)
    errors: list = []
    if not isinstance(data, dict) or data.get("statewitness_receipt") != 1:
        raise SpecError(f"{source}: not a receipt (expected `statewitness_receipt: 1`)")
    unknown = set(data) - RECEIPT_KEYS
    if unknown:
        errors.append(f"unknown key(s): {', '.join(sorted(map(str, unknown)))}")
    started, finished = parse_time(data.get("started_at")), parse_time(data.get("finished_at"))
    for key, stamp in (("started_at", started), ("finished_at", finished)):
        if data.get(key) is not None and stamp is None:
            errors.append(f"`{key}` is not a time such as 2026-11-10T09:00:00Z")
    window = Window(started, finished)
    if started and finished and finished < started:
        errors.append("`finished_at` is before `started_at`")
    repo = data.get("repo")
    if repo is not None and not isinstance(repo, str):
        errors.append("`repo` must be a path")
    commits = list(data.get("commits") or [])
    if data.get("commit"):
        commits.insert(0, data["commit"])
    files = data.get("files_written") or []
    if not isinstance(files, list):
        errors.append("`files_written` must be a list of paths")
        files = []
    raw_claims: list = []
    for sha in commits:
        raw_claims.append({"id": f"commit-{str(sha)[:10]}", "commit": sha, "repo": repo,
                           **({"within_run": True} if window.present() else {})})
    for name in files:
        raw_claims.append({"id": f"file-{name}", "file": str(name)})
    tests = data.get("tests")
    if tests is not None:
        if not isinstance(tests, dict) or "command" not in tests or "exit_code" not in tests:
            errors.append("`tests` needs `command` and `exit_code`")
        else:
            raw_claims.append({"id": "tests", "command": tests["command"], "exit_code": 0,
                               "recorded_exit_code": tests["exit_code"], **({"cwd": repo} if repo else {})})
    if repo is None and commits:
        errors.append("`commit` needs `repo`")
    claims = [c for c in (_check_claim(i, item, errors) for i, item in enumerate(raw_claims)) if c is not None]
    # a file written by the run is relative to the repo it worked in
    if repo:
        for claim in claims:
            if claim.kind == "file" and not os.path.isabs(claim.params["file"]):
                claim.params["file"] = str(FsPath(repo) / claim.params["file"])
                claim.params["anchor"] = repo
    _finish(claims, window, errors)
    return claims, window, str(data.get("task") or source.stem)


# ------------------------------------------------------------------ checking

def _path(raw: str, root: FsPath) -> FsPath:
    p = FsPath(os.path.expandvars(raw)).expanduser()
    return p if p.is_absolute() else root / p


def _git(repo: FsPath, args: list, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _check_commit(claim: Claim, root: FsPath, window: Window, timeout: float) -> ClaimResult:
    p = claim.params
    sha = p["commit"].strip()
    repo = _path(p["repo"], root)
    shown = p["repo"] if len(p["repo"]) <= 50 else "..." + p["repo"][-47:]
    subject = f"commit {sha[:10]} in {shown}"
    make = lambda result, reason, **detail: ClaimResult(claim.id, "commit", subject, result, reason, detail)  # noqa: E731
    if not repo.is_dir():
        return make(CANNOT_CHECK, "the repo path does not exist, so the commit could not be looked up")
    if shutil.which("git") is None:
        return make(CANNOT_CHECK, "git is not installed or not on PATH")
    try:
        probe = _git(repo, ["rev-parse", "--git-dir"], timeout)
        if probe.returncode != 0:
            why = "git refused to read it (for example an ownership check)" if "dubious" in probe.stderr else "the folder is not a git repository"
            return make(CANNOT_CHECK, f"{why}, so the commit could not be looked up")
        found = _git(repo, ["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"], timeout)
        if found.returncode == 1 and not found.stderr.strip():
            shallow = _git(repo, ["rev-parse", "--is-shallow-repository"], timeout)
            if shallow.returncode == 0 and shallow.stdout.strip() == "true":
                return make(CANNOT_CHECK, "the repo is a shallow clone, so a commit outside the fetched history cannot be ruled out")
            return make(FALSE, "no commit with this id exists in the repo")
        if found.returncode != 0:
            why = "the abbreviated id matches more than one object" if "ambiguous" in found.stderr else "git could not look the id up"
            return make(CANNOT_CHECK, why)
        full = found.stdout.strip()
        use_window = Window(parse_time(p.get("from")), parse_time(p.get("to")))
        if not use_window.present():
            use_window = window
        if not p.get("within_run"):
            return make(TRUE, "the commit exists in the repo", commit=full)
        field_name = "%at" if p.get("date") == "author" else "%ct"
        stamp = _git(repo, ["show", "-s", f"--format={field_name}", full], timeout)
        try:
            moment = datetime.fromtimestamp(int(stamp.stdout.strip()), timezone.utc)
        except ValueError:
            return make(CANNOT_CHECK, "the commit exists but its date could not be read", commit=full)
        shown = moment.isoformat()
        if use_window.contains(moment):
            return make(TRUE, f"the commit exists and its {p.get('date', 'committer')} date {shown} is inside the run window",
                        commit=full, commit_date=shown)
        return make(NOT_THIS_RUN, f"the commit exists, but its {p.get('date', 'committer')} date {shown} is outside the run window; "
                    "a real commit, not one this run made", commit=full, commit_date=shown, run_window=use_window.to_dict())
    except subprocess.TimeoutExpired:
        return make(CANNOT_CHECK, f"git did not answer within {timeout:g} seconds")
    except OSError as exc:
        return make(CANNOT_CHECK, f"git could not be run ({exc.strerror or exc})")


def _check_file(claim: Claim, root: FsPath) -> ClaimResult:
    p = claim.params
    path = _path(p["file"], root)
    subject = "file " + (p["file"] if len(p["file"]) <= 60 else "..." + p["file"][-57:])
    make = lambda result, reason, **detail: ClaimResult(claim.id, "file", subject, result, reason, detail)  # noqa: E731
    want = p.get("exists", True)
    if p.get("anchor") and not _path(str(p["anchor"]), root).is_dir():
        # The folder the file is relative to is not there (a repo that is not mounted): the file's
        # absence says nothing about the claim.
        return make(CANNOT_CHECK, "the folder this file is relative to does not exist, so the file could not be looked up")
    try:
        info = path.stat()
    except FileNotFoundError:
        return make(TRUE if not want else FALSE, "the path does not exist" if want else "the path does not exist, as claimed")
    except (PermissionError, OSError) as exc:
        return make(CANNOT_CHECK, f"the path could not be read ({exc.strerror or exc})")
    if not want:
        return make(FALSE, "the path exists, but the claim says it does not")
    if path.is_dir():
        return make(FALSE, "the path is a folder, not a file")
    if "sha256" not in p and "contains" not in p:
        return make(TRUE, f"the file exists ({info.st_size} bytes)", size=info.st_size)
    if info.st_size > MAX_READ:
        return make(CANNOT_CHECK, "the file is too large to read for a content check")
    try:
        data = path.read_bytes()
    except OSError as exc:
        return make(CANNOT_CHECK, f"the file could not be read ({exc.strerror or exc})")
    if "sha256" in p and hashlib.sha256(data).hexdigest() != str(p["sha256"]).lower():
        return make(FALSE, "the file exists but its SHA-256 differs from the claim")
    if "contains" in p and str(p["contains"]) not in data.decode("utf-8", errors="replace"):
        return make(FALSE, "the file exists but does not contain the claimed text")
    return make(TRUE, "the file exists and matches", size=info.st_size)


def _check_command(claim: Claim, root: FsPath, allowed: bool, default_timeout: float) -> ClaimResult:
    p = claim.params
    cmd = p["command"]
    shell = isinstance(cmd, str)
    text = cmd if shell else " ".join(str(c) for c in cmd)
    subject = "command " + (text if len(text) <= 60 else text[:57] + "...")
    want = p.get("exit_code", 0)
    make = lambda result, reason, **detail: ClaimResult(claim.id, "command", subject, result, reason, detail)  # noqa: E731
    recorded = p.get("recorded_exit_code")
    if recorded is not None and recorded != want:
        return make(FALSE, f"the receipt itself records exit code {recorded} for this command, not {want}", recorded_exit_code=recorded)
    if not allowed:
        reason = "the command was not re-run (pass --run-commands to allow it)"
        if recorded is not None:
            reason += f"; the receipt records exit code {recorded}, which is the worker's own word"
        return make(CANNOT_CHECK, reason)
    cwd = _path(str(p["cwd"]), root) if p.get("cwd") else root
    if not cwd.is_dir():
        return make(CANNOT_CHECK, "the working folder does not exist")
    timeout = float(p.get("timeout", default_timeout))
    try:
        proc = subprocess.run(cmd if shell else [str(c) for c in cmd], shell=shell, cwd=str(cwd), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return make(CANNOT_CHECK, f"the command did not finish within {timeout:g} seconds")
    except OSError as exc:
        return make(CANNOT_CHECK, f"the command could not be started ({exc.strerror or exc})")
    if shell and proc.returncode == 127:
        return make(CANNOT_CHECK, "the shell could not find the command (exit 127)")
    if proc.returncode != want:
        return make(FALSE, f"the command exited {proc.returncode}, the claim says {want}", exit_code=proc.returncode)
    out = proc.stdout or ""
    if "stdout_contains" in p and str(p["stdout_contains"]) not in out:
        return make(FALSE, f"the command exited {want} but its output does not contain the claimed text", exit_code=proc.returncode)
    if "stdout_regex" in p and re.search(str(p["stdout_regex"]), out, re.MULTILINE) is None:
        return make(FALSE, f"the command exited {want} but its output does not match the claimed pattern", exit_code=proc.returncode)
    return make(TRUE, f"the command exited {want}" + (" and its output matched" if ("stdout_contains" in p or "stdout_regex" in p) else ""),
                exit_code=proc.returncode)


def _check_sqlite(claim: Claim, root: FsPath) -> ClaimResult:
    p = claim.params
    path = _path(p["sqlite"], root)
    subject = f"sqlite {p['sqlite']}: {p['query'] if len(p['query']) <= 50 else p['query'][:47] + '...'}"
    make = lambda result, reason, **detail: ClaimResult(claim.id, "sqlite", subject, result, reason, detail)  # noqa: E731
    cfg = {"sqlite": str(path), "query": p["query"], "scalar": True, "timeout": p.get("timeout", 5)}
    try:
        value = _probe_sqlite(cfg, root, {})
    except (ProbeError, sqlite3.Error) as exc:
        return make(CANNOT_CHECK, f"the query could not run ({str(exc)[:120]})")
    if value is MISSING:
        return make(CANNOT_CHECK, "the database file does not exist, so the query could not run")
    if value_matches(p["equals"], value):
        return make(TRUE, "the first value returned equals the claim")
    return make(FALSE, "the query ran and its first value differs from the claim" if value is not None
                else "the query ran and returned no value, or NULL")


def _check_http(claim: Claim, root: FsPath) -> ClaimResult:
    p = claim.params
    subject = f"http {p['http']}"
    make = lambda result, reason, **detail: ClaimResult(claim.id, "http", subject, result, reason, detail)  # noqa: E731
    cfg = {"http": p["http"], "as": "text", "timeout": p.get("timeout", 10), "headers": p.get("headers") or {}}
    try:
        got = _probe_http(cfg, root, {})
    except ProbeError as exc:
        return make(CANNOT_CHECK, f"the endpoint could not be reached ({str(exc)[:120]})")
    want = p.get("status", 200)
    if got["status"] != want:
        return make(FALSE, f"the endpoint answered {got['status']}, the claim says {want}", status=got["status"])
    if "body_contains" in p and str(p["body_contains"]) not in str(got["body"]):
        return make(FALSE, "the endpoint answered but its body does not contain the claimed text", status=got["status"])
    return make(TRUE, f"the endpoint answered {got['status']}" + (" and its body matched" if "body_contains" in p else ""), status=got["status"])


def verify_claims(claims: list, window: Window, root: Any, *, source: str = "claims", run_commands: bool = False,
                  timeout: float = COMMAND_TIMEOUT, git_timeout: float = GIT_TIMEOUT, now: Optional[datetime] = None) -> VerifyResult:
    """Check every claim against the current state. A failing probe is CANNOT_CHECK, never FALSE."""
    base = FsPath(root)
    results = []
    for claim in claims:
        try:
            if claim.kind == "commit":
                result = _check_commit(claim, base, window, git_timeout)
            elif claim.kind == "file":
                result = _check_file(claim, base)
            elif claim.kind == "command":
                result = _check_command(claim, base, run_commands, timeout)
            elif claim.kind == "sqlite":
                result = _check_sqlite(claim, base)
            else:
                result = _check_http(claim, base)
        except Exception as exc:  # a probe bug or an odd platform error must not read as a false claim
            result = ClaimResult(claim.id, claim.kind, claim.kind, CANNOT_CHECK, f"the check failed unexpectedly ({type(exc).__name__})")
        results.append(result)
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    return VerifyResult(source=source, claims=results, window=window, checked_at=stamp, commands_allowed=run_commands, root=str(base))


# ------------------------------------------------------------------ receipts

def write_receipt(out: Any, *, repo: str, commits: list, files: list, test_command: Optional[str] = None,
                  test_exit_code: Optional[int] = None, started_at: Optional[str] = None,
                  finished_at: Optional[str] = None, task: Optional[str] = None, git_timeout: float = GIT_TIMEOUT) -> dict:
    """Write the receipt a worker leaves at the end of a run. ``HEAD`` and other names are resolved to full ids."""
    resolved = []
    for name in commits:
        try:
            proc = _git(FsPath(repo), ["rev-parse", "--verify", "--quiet", f"{name}^{{commit}}"], git_timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise SpecError("git could not be run to resolve the commit") from None
        if proc.returncode != 0:
            raise SpecError("the commit could not be resolved in the repo")
        resolved.append(proc.stdout.strip())
    if (test_command is None) != (test_exit_code is None):
        raise SpecError("give both the test command and its exit code, or neither")
    data: dict = {"statewitness_receipt": 1}
    if task:
        data["task"] = task
    data["repo"] = repo
    if resolved:
        data["commits"] = resolved
    data["files_written"] = list(files)
    if test_command is not None:
        data["tests"] = {"command": test_command, "exit_code": test_exit_code}
    if started_at:
        data["started_at"] = started_at
    data["finished_at"] = finished_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    target = FsPath(out)
    if target.parent != FsPath(""):
        target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    return data
