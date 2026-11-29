# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Probes read the outside world into a state tree.

Every probe is read-only. A probe that cannot read its target raises
ProbeError, and the run ends as UNVERIFIABLE instead of passing by accident.
A target that simply does not exist (a file not created yet) is normal state
and is recorded as absent.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path as FsPath
from typing import Any

from .paths import MISSING, escape_key, prune

PROBE_KINDS = ("sqlite", "file", "dir", "http", "command")
MAX_DIR_FILES = 20000


class ProbeError(Exception):
    """A probe could not read its target."""


@dataclass
class Snapshot:
    state: dict
    meta: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    taken_at: str = ""

    def to_dict(self) -> dict:
        return {
            "statewitness_snapshot": 1,
            "taken_at": self.taken_at,
            "state": self.state,
            "meta": self.meta,
            "warnings": self.warnings,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Snapshot":
        if not isinstance(data, dict) or "state" not in data:
            raise ProbeError("not a StateWitness snapshot file")
        return cls(
            state=data["state"],
            meta=data.get("meta", {}),
            warnings=data.get("warnings", []),
            taken_at=data.get("taken_at", ""),
        )


_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")



def _row_key(values: list) -> str:
    """One text key for a row. A single-column key is the value as text.

    A multi-column key joins its parts with ``|``. A part that itself holds
    ``|`` or a backslash is escaped, and NULL is written ``\\N``, so two
    different rows can never share a key: ("a|b", "c") and ("a", "b|c") differ.
    """
    if len(values) == 1:
        return str(values[0])
    parts = []
    for value in values:
        if value is None:
            parts.append("\\N")
        else:
            parts.append(str(value).replace("\\", "\\\\").replace("|", "\\|"))
    return "|".join(parts)


def expand_env(text: str) -> str:
    """Replace ``${NAME}`` with the environment value. Unset names are errors."""

    def sub(m: "re.Match[str]") -> str:
        name = m.group(1)
        if name not in os.environ:
            raise ProbeError(f"environment variable {name} is not set")
        return os.environ[name]

    return _ENV.sub(sub, text)


def _fs_path(raw: str, root: FsPath) -> FsPath:
    p = FsPath(expand_env(str(raw))).expanduser()
    return p if p.is_absolute() else root / p


def _cell(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        data = bytes(value)
        return {"$blob": hashlib.sha256(data).hexdigest()[:16], "size": len(data)}
    return value


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _probe_sqlite(cfg: dict, root: FsPath, meta: dict) -> Any:
    path = _fs_path(cfg["sqlite"], root)
    if not path.exists():
        return MISSING
    try:
        con = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro", uri=True, timeout=float(cfg.get("timeout", 5))
        )
    except sqlite3.Error as exc:
        raise ProbeError(f"cannot open {path}: {exc}") from exc
    try:
        con.row_factory = sqlite3.Row
        if "query" in cfg:
            return _sqlite_query(con, cfg)
        return _sqlite_tables(con, cfg, meta)
    except sqlite3.Error as exc:
        raise ProbeError(f"sqlite error in {path.name}: {exc}") from exc
    finally:
        con.close()


def _sqlite_query(con: sqlite3.Connection, cfg: dict) -> Any:
    rows = [{k: _cell(r[k]) for k in r.keys()} for r in con.execute(cfg["query"])]
    if cfg.get("scalar"):
        if not rows:
            return None
        return next(iter(rows[0].values()))
    key = cfg.get("key")
    if key is None:
        return rows
    cols = [key] if isinstance(key, str) else list(key)
    out: dict = {}
    for row in rows:
        try:
            k = escape_key(_row_key([row[c] for c in cols]))
        except KeyError as exc:
            raise ProbeError(f"key column {exc.args[0]!r} is not in the query result") from exc
        if k in out:
            raise ProbeError(f"key {cols} is not unique in the query result (duplicate {k!r})")
        out[k] = row
    return out


def _sqlite_tables(con: sqlite3.Connection, cfg: dict, meta: dict) -> dict:
    names = [
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    wanted = cfg.get("tables")
    if wanted:
        unknown = [t for t in wanted if t not in names]
        if unknown:
            raise ProbeError(f"table(s) not found: {', '.join(unknown)}")
        names = [t for t in names if t in wanted]
    names = [t for t in names if t not in set(cfg.get("exclude") or [])]
    out: dict = {}
    pk_meta: dict = {}
    for table in names:
        info = con.execute(f"PRAGMA table_info({_quote(table)})").fetchall()
        pk_cols = [r["name"] for r in sorted(info, key=lambda r: r["pk"]) if r["pk"] > 0]
        rows: dict = {}
        if pk_cols:
            for r in con.execute(f"SELECT * FROM {_quote(table)}"):
                key = escape_key(_row_key([r[c] for c in pk_cols]))
                rows[key] = {k: _cell(r[k]) for k in r.keys()}
        else:
            for r in con.execute(f'SELECT rowid AS "__rowid__", * FROM {_quote(table)}'):
                rows[str(r["__rowid__"])] = {
                    k: _cell(r[k]) for k in r.keys() if k != "__rowid__"
                }
        out[escape_key(table)] = rows
        pk_meta[escape_key(table)] = pk_cols
    meta["pk"] = pk_meta
    return out


def _file_value(path: FsPath, mode: str) -> Any:
    data = path.read_bytes()
    if mode == "hash":
        return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    text = data.decode("utf-8", errors="replace")
    if mode == "text":
        return text
    if mode == "lines":
        return text.splitlines()
    try:
        return json.loads(text)
    except ValueError:
        return {"$unparsed": text[:200]}


def _probe_file(cfg: dict, root: FsPath, meta: dict) -> Any:
    path = _fs_path(cfg["file"], root)
    if not path.is_file():
        return MISSING
    try:
        return _file_value(path, cfg.get("as", "hash"))
    except OSError as exc:
        raise ProbeError(f"cannot read {path}: {exc}") from exc


def _probe_dir(cfg: dict, root: FsPath, meta: dict) -> Any:
    base = _fs_path(cfg["dir"], root)
    if not base.is_dir():
        return MISSING
    mode = cfg.get("as", "hash")
    tree: dict = {}
    count = 0
    try:
        for path in sorted(base.glob(cfg.get("glob", "**/*"))):
            if not path.is_file():
                continue
            count += 1
            if count > MAX_DIR_FILES:
                raise ProbeError(f"{base} has more than {MAX_DIR_FILES} files; narrow it with glob")
            node = tree
            parts = path.relative_to(base).parts
            for part in parts[:-1]:
                node = node.setdefault(escape_key(part), {})
            node[escape_key(parts[-1])] = _file_value(path, mode)
    except OSError as exc:
        raise ProbeError(f"cannot read {base}: {exc}") from exc
    return tree


def _probe_http(cfg: dict, root: FsPath, meta: dict) -> Any:
    url = expand_env(cfg["http"])
    headers = {k: expand_env(str(v)) for k, v in (cfg.get("headers") or {}).items()}
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=float(cfg.get("timeout", 10))) as resp:
            status, body = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read()
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ProbeError(f"cannot reach {url}: {exc}") from exc
    text = body.decode("utf-8", errors="replace")
    if cfg.get("as", "json") == "json":
        try:
            return {"status": status, "body": json.loads(text)}
        except ValueError:
            pass
    return {"status": status, "body": text}


def _probe_command(cfg: dict, root: FsPath, meta: dict) -> Any:
    cmd = cfg["command"]
    shell = isinstance(cmd, str)
    cmd = expand_env(cmd) if shell else [expand_env(str(c)) for c in cmd]
    try:
        proc = subprocess.run(
            cmd,
            shell=shell,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(cfg.get("timeout", 30)),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProbeError(f"command probe failed: {exc}") from exc
    if proc.returncode != 0 and not cfg.get("allow_fail"):
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        raise ProbeError(f"command probe exited {proc.returncode}: {tail}")
    mode = cfg.get("as", "text")
    out = proc.stdout
    if mode == "json":
        try:
            return json.loads(out)
        except ValueError as exc:
            raise ProbeError(f"command probe did not print JSON: {exc}") from exc
    if mode == "lines":
        return out.splitlines()
    return out.strip()


_PROBES = {
    "sqlite": _probe_sqlite,
    "file": _probe_file,
    "dir": _probe_dir,
    "http": _probe_http,
    "command": _probe_command,
}


def probe_kind(cfg: dict) -> str:
    kinds = [k for k in PROBE_KINDS if k in cfg]
    if len(kinds) != 1:
        raise ProbeError(f"a resource needs exactly one of: {', '.join(PROBE_KINDS)}")
    return kinds[0]


def take_snapshot(spec: Any) -> Snapshot:
    """Read every resource in the spec. Raises ProbeError when one cannot be read."""
    state: dict = {}
    meta: dict = {}
    warnings: list = []
    for name, cfg in spec.resources.items():
        kind = probe_kind(cfg)
        res_meta: dict = {"kind": kind}
        try:
            value = _PROBES[kind](cfg, spec.root, res_meta)
        except ProbeError as exc:
            raise ProbeError(f"resource {name!r}: {exc}") from exc
        meta[name] = res_meta
        if value is MISSING:
            warnings.append(f"resource {name!r} does not exist ({kind}: {cfg[kind]})")
            continue
        state[name] = value
    state = prune(state, spec.ignore)
    return Snapshot(
        state=state,
        meta=meta,
        warnings=warnings,
        taken_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
