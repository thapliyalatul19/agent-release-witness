# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""`statewitness verify`: claims checked after the fact, and the receipt a worker leaves."""
from __future__ import annotations

import http.server
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET

import pytest

from statewitness.claims import (CANNOT_CHECK, FALSE, NOT_THIS_RUN, TRUE, Window, load_claims, load_receipt,
                                 parse_time, verify_claims, write_receipt)
from statewitness.cli import main
from statewitness.spec import SpecError

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def git(repo, *args, when=None):
    env = dict(os.environ, GIT_AUTHOR_NAME="Synthetic", GIT_AUTHOR_EMAIL="s@example.invalid",
               GIT_COMMITTER_NAME="Synthetic", GIT_COMMITTER_EMAIL="s@example.invalid")
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    git(folder, "init", "-q")
    (folder / "a.txt").write_text("alpha\n", encoding="utf-8")
    git(folder, "add", "a.txt")
    git(folder, "commit", "-q", "-m", "first", when="2026-03-01T10:00:00+00:00")
    first = git(folder, "rev-parse", "HEAD")
    (folder / "b.txt").write_text("beta\n", encoding="utf-8")
    git(folder, "add", "b.txt")
    git(folder, "commit", "-q", "-m", "second", when="2026-03-05T10:00:00+00:00")
    return folder, first, git(folder, "rev-parse", "HEAD")


def claims_file(tmp_path, claims, run=None, name="claims.json"):
    data = {"claims": claims}
    if run:
        data["run"] = run
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def verify(tmp_path, claims, *flags, run=None, capsys=None):
    path = claims_file(tmp_path, claims, run)
    out = tmp_path / "result.json"
    code = main(["verify", str(path), "--no-color", "--json", str(out), *flags])
    return code, json.loads(out.read_text(encoding="utf-8")) if out.exists() else None


def outcomes(result):
    return {c["id"]: c["result"] for c in result["claims"]}


def test_a_real_commit_is_true_an_invented_one_is_false_and_a_missing_repo_cannot_be_checked(tmp_path, repo):
    folder, first, second = repo
    code, result = verify(tmp_path, [
        {"id": "real", "commit": first, "repo": str(folder)},
        {"id": "short", "commit": second[:9], "repo": str(folder)},
        {"id": "invented", "commit": "1" * 40, "repo": str(folder)},
        {"id": "short-invented", "commit": "abc1234", "repo": str(folder)},
        {"id": "no-repo", "commit": first, "repo": str(tmp_path / "does-not-exist")},
        {"id": "not-git", "commit": first, "repo": str(tmp_path)},
    ])
    assert outcomes(result) == {"real": TRUE, "short": TRUE, "invented": FALSE, "short-invented": FALSE,
                                "no-repo": CANNOT_CHECK, "not-git": CANNOT_CHECK}
    assert result["counts"] == {TRUE: 2, FALSE: 2, CANNOT_CHECK: 2, NOT_THIS_RUN: 0}
    assert code == 1 and result["verdict"] == "FALSE_CLAIMS"  # a false claim outranks one that could not be checked
    reasons = {c["id"]: c["reason"] for c in result["claims"]}
    assert "does not exist" in reasons["no-repo"] and "not a git repository" in reasons["not-git"]


def test_a_probe_that_cannot_run_is_never_reported_as_a_false_claim(tmp_path, repo, monkeypatch):
    folder, first, _ = repo
    monkeypatch.setattr(shutil, "which", lambda name: None)  # git "is not installed"
    code, result = verify(tmp_path, [{"id": "real", "commit": first, "repo": str(folder)}])
    assert outcomes(result) == {"real": CANNOT_CHECK} and code == 3 and result["verdict"] == "UNVERIFIABLE"


def test_a_shallow_clone_cannot_rule_a_commit_out(tmp_path, repo):
    folder, first, second = repo
    shallow = tmp_path / "shallow"
    done = subprocess.run(["git", "clone", "-q", "--depth", "1", folder.resolve().as_uri(), str(shallow)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    code, result = verify(tmp_path, [{"id": "old", "commit": first, "repo": str(shallow)},
                                     {"id": "tip", "commit": second, "repo": str(shallow)}])
    assert outcomes(result) == {"old": CANNOT_CHECK, "tip": TRUE} and code == 3


def test_freshness_window_separates_a_real_commit_from_one_this_run_made(tmp_path, repo):
    folder, first, second = repo
    window = {"from": "2026-03-04T00:00:00Z", "to": "2026-03-06T00:00:00Z"}
    code, result = verify(tmp_path, [
        {"id": "made-now", "commit": second, "repo": str(folder), "within_run": True},
        {"id": "older", "commit": first, "repo": str(folder), "within_run": True},
        {"id": "no-rule", "commit": first, "repo": str(folder)},
    ], run=window)
    assert outcomes(result) == {"made-now": TRUE, "older": NOT_THIS_RUN, "no-rule": TRUE}
    assert code == 1 and "real commit, not one this run made" in {c["id"]: c["reason"] for c in result["claims"]}["older"]
    detail = {c["id"]: c["detail"] for c in result["claims"]}["older"]
    assert detail["commit_date"].startswith("2026-03-01")


def test_within_run_without_a_window_is_a_claims_error(tmp_path, repo, capsys):
    folder, first, _ = repo
    code, result = verify(tmp_path, [{"id": "x", "commit": first, "repo": str(folder), "within_run": True}])
    assert code == 64 and result is None and "run window" in capsys.readouterr().err


def test_claim_own_window_overrides_and_author_date_can_be_chosen(tmp_path, repo):
    folder, first, second = repo
    code, result = verify(tmp_path, [
        {"id": "own", "commit": first, "repo": str(folder), "within_run": True, "from": "2026-02-28T00:00:00Z", "to": "2026-03-02T00:00:00Z"},
        {"id": "author", "commit": second, "repo": str(folder), "within_run": True, "date": "author",
         "from": "2026-03-05T00:00:00Z", "to": "2026-03-05T23:00:00Z"},
    ])
    assert outcomes(result) == {"own": TRUE, "author": TRUE} and code == 0


def test_file_claims(tmp_path):
    (tmp_path / "out.txt").write_bytes(b"hello world\n")  # bytes: a text-mode write would add a carriage return on Windows
    (tmp_path / "folder").mkdir()
    digest = __import__("hashlib").sha256(b"hello world\n").hexdigest()
    code, result = verify(tmp_path, [
        {"id": "exists", "file": "out.txt"},
        {"id": "gone", "file": "missing.txt"},
        {"id": "absent-ok", "file": "missing.txt", "exists": False},
        {"id": "present-not-ok", "file": "out.txt", "exists": False},
        {"id": "is-folder", "file": "folder"},
        {"id": "text", "file": "out.txt", "contains": "hello"},
        {"id": "text-wrong", "file": "out.txt", "contains": "goodbye"},
        {"id": "hash", "file": "out.txt", "sha256": digest},
        {"id": "hash-wrong", "file": "out.txt", "sha256": "0" * 64},
    ])
    assert outcomes(result) == {"exists": TRUE, "gone": FALSE, "absent-ok": TRUE, "present-not-ok": FALSE,
                                "is-folder": FALSE, "text": TRUE, "text-wrong": FALSE, "hash": TRUE, "hash-wrong": FALSE}


def test_an_unreadable_path_cannot_be_checked(tmp_path, monkeypatch):
    target = tmp_path / "secret.txt"
    target.write_text("x", encoding="utf-8")
    real = type(target).stat

    def refuse(self, *args, **kwargs):
        if self.name == "secret.txt":
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(type(target), "stat", refuse)
    code, result = verify(tmp_path, [{"id": "locked", "file": "secret.txt"}])
    assert outcomes(result) == {"locked": CANNOT_CHECK} and code == 3


def test_command_claims_run_only_when_allowed(tmp_path):
    py = sys.executable
    claims = [
        {"id": "ok", "command": [py, "-c", "print('all green')"], "stdout_contains": "green"},
        {"id": "fails", "command": [py, "-c", "import sys; sys.exit(3)"]},
        {"id": "expects-3", "command": [py, "-c", "import sys; sys.exit(3)"], "exit_code": 3},
        {"id": "wrong-output", "command": [py, "-c", "print('red')"], "stdout_contains": "green"},
        {"id": "pattern", "command": [py, "-c", "print('v1.2')"], "stdout_regex": r"^v\d+\.\d+$"},
        {"id": "no-such-program", "command": ["definitely-not-a-program-xyzzy", "--version"]},
    ]
    code, result = verify(tmp_path, claims)  # default: nothing is run
    assert set(outcomes(result).values()) == {CANNOT_CHECK} and code == 3
    assert "--run-commands" in result["claims"][0]["reason"] and result["commands_allowed"] is False
    code, result = verify(tmp_path, claims, "--run-commands")
    assert outcomes(result) == {"ok": TRUE, "fails": FALSE, "expects-3": TRUE, "wrong-output": FALSE, "pattern": TRUE,
                                "no-such-program": CANNOT_CHECK}
    assert code == 1


def test_a_command_that_times_out_cannot_be_checked(tmp_path):
    code, result = verify(tmp_path, [{"id": "slow", "command": [sys.executable, "-c", "import time; time.sleep(5)"], "timeout": 0.3}],
                          "--run-commands")
    assert outcomes(result) == {"slow": CANNOT_CHECK} and "did not finish" in result["claims"][0]["reason"]


def test_sqlite_claims(tmp_path):
    db = tmp_path / "shop.db"
    con = sqlite3.connect(db)
    con.execute("create table orders (id integer primary key, status text)")
    con.execute("insert into orders values (1001, 'refunded')")
    con.commit()
    con.close()
    code, result = verify(tmp_path, [
        {"id": "ok", "sqlite": "shop.db", "query": "select status from orders where id = 1001", "equals": "refunded"},
        {"id": "differs", "sqlite": "shop.db", "query": "select status from orders where id = 1001", "equals": "paid"},
        {"id": "no-row", "sqlite": "shop.db", "query": "select status from orders where id = 9", "equals": "refunded"},
        {"id": "bad-table", "sqlite": "shop.db", "query": "select status from nothing", "equals": "x"},
        {"id": "no-db", "sqlite": "gone.db", "query": "select 1", "equals": 1},
    ])
    assert outcomes(result) == {"ok": TRUE, "differs": FALSE, "no-row": FALSE, "bad-table": CANNOT_CHECK, "no-db": CANNOT_CHECK}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        code = 200 if self.path == "/health" else 404
        body = b'{"state": "ready"}' if code == 200 else b"nope"
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def test_http_claims(tmp_path):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    closed = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    dead_port = closed.server_address[1]
    closed.server_close()
    try:
        code, result = verify(tmp_path, [
            {"id": "up", "http": f"http://127.0.0.1:{port}/health", "body_contains": "ready"},
            {"id": "wrong-body", "http": f"http://127.0.0.1:{port}/health", "body_contains": "broken"},
            {"id": "not-found", "http": f"http://127.0.0.1:{port}/missing"},
            {"id": "expects-404", "http": f"http://127.0.0.1:{port}/missing", "status": 404},
            {"id": "unreachable", "http": f"http://127.0.0.1:{dead_port}/health", "timeout": 2},
        ])
    finally:
        server.shutdown()
    assert outcomes(result) == {"up": TRUE, "wrong-body": FALSE, "not-found": FALSE, "expects-404": TRUE,
                                "unreachable": CANNOT_CHECK}


def test_exit_codes_follow_the_existing_scheme(tmp_path):
    (tmp_path / "here.txt").write_text("x", encoding="utf-8")
    assert verify(tmp_path, [{"file": "here.txt"}])[0] == 0
    assert verify(tmp_path, [{"file": "here.txt"}, {"command": ["x"]}])[0] == 3  # TRUE + CANNOT_CHECK
    assert verify(tmp_path, [{"file": "here.txt"}, {"file": "nope.txt"}])[0] == 1
    assert verify(tmp_path, [{"file": "nope.txt"}, {"command": ["x"]}])[0] == 1  # FALSE outranks CANNOT_CHECK


@pytest.mark.parametrize("claims, fragment", [
    ([], "no claims"),
    ([{"file": "a", "commit": "abc1234", "repo": "r"}], "exactly one of"),
    ([{"commit": "not-hex!", "repo": "r"}], "7 to 40 hex"),
    ([{"commit": "abc1234"}], "needs `repo`"),
    ([{"file": "a", "surprise": 1}], "unknown key"),
    ([{"file": "a", "id": "x"}, {"file": "b", "id": "x"}], "used twice"),
    ([{"sqlite": "d.db", "query": "select 1"}], "needs `query`"),
    ([{"http": "ftp://x"}], "http or https"),
])
def test_a_bad_claims_file_stops_with_every_problem_named(tmp_path, capsys, claims, fragment):
    code, result = verify(tmp_path, claims)
    assert code == 64 and result is None and fragment in capsys.readouterr().err


def test_a_receipt_makes_done_checkable(tmp_path, repo):
    folder, first, second = repo
    (folder / "report.txt").write_text("done\n", encoding="utf-8")
    receipt = tmp_path / "receipt.json"
    code = main(["receipt", "--out", str(receipt), "--repo", str(folder), "--commit", "HEAD", "--file", "report.txt",
                 "--file", "never-written.txt", "--test-command", f"{sys.executable} -c pass", "--test-exit-code", "0",
                 "--started", "2026-03-05T09:00:00Z", "--finished", "2026-03-05T11:00:00Z", "--task", "demo"])
    assert code == 0
    saved = json.loads(receipt.read_text(encoding="utf-8"))
    assert saved["statewitness_receipt"] == 1 and saved["commits"] == [second]  # HEAD became a full id
    out = tmp_path / "r.json"
    code = main(["verify", "--receipt", str(receipt), "--no-color", "--json", str(out)])
    result = json.loads(out.read_text(encoding="utf-8"))
    assert outcomes(result) == {f"commit-{second[:10]}": TRUE, "file-report.txt": TRUE, "file-never-written.txt": FALSE,
                                "tests": CANNOT_CHECK}
    assert code == 1
    assert result["run_window"]["from"].startswith("2026-03-05T09:00:00")
    # a receipt for a commit from before the run is a claim the run did not earn
    stale = tmp_path / "stale.json"
    write_receipt(stale, repo=str(folder), commits=[first], files=[], started_at="2026-03-05T09:00:00Z",
                  finished_at="2026-03-05T11:00:00Z")
    code = main(["verify", "--receipt", str(stale), "--no-color", "--json", str(out)])
    assert outcomes(json.loads(out.read_text(encoding="utf-8"))) == {f"commit-{first[:10]}": NOT_THIS_RUN} and code == 1


def test_a_receipt_test_run_is_checked_only_on_request_and_a_recorded_failure_is_false(tmp_path, repo):
    folder, _, second = repo
    py = sys.executable
    good = tmp_path / "good.json"
    write_receipt(good, repo=str(folder), commits=[], files=["a.txt"], test_command=f'"{py}" -c "import sys; sys.exit(0)"', test_exit_code=0)
    out = tmp_path / "o.json"
    assert main(["verify", "--receipt", str(good), "--no-color", "--json", str(out)]) == 3
    assert "worker's own word" in json.loads(out.read_text(encoding="utf-8"))["claims"][-1]["reason"]
    assert main(["verify", "--receipt", str(good), "--run-commands", "--no-color", "--json", str(out)]) == 0
    bad = tmp_path / "bad.json"
    write_receipt(bad, repo=str(folder), commits=[], files=["a.txt"], test_command="pytest -q", test_exit_code=1)
    assert main(["verify", "--receipt", str(bad), "--no-color", "--json", str(out)]) == 1  # no re-run needed
    assert "records exit code 1" in json.loads(out.read_text(encoding="utf-8"))["claims"][-1]["reason"]


def test_a_receipt_with_unknown_fields_or_no_marker_is_refused(tmp_path):
    odd = tmp_path / "odd.json"
    odd.write_text(json.dumps({"statewitness_receipt": 1, "files_written": ["a"], "nope": 1}), encoding="utf-8")
    with pytest.raises(SpecError):
        load_receipt(odd)
    plain = tmp_path / "plain.json"
    plain.write_text(json.dumps({"files_written": ["a"]}), encoding="utf-8")
    with pytest.raises(SpecError):
        load_receipt(plain)


def test_every_report_format_is_written(tmp_path, repo):
    folder, first, _ = repo
    path = claims_file(tmp_path, [{"id": "real", "commit": first, "repo": str(folder)},
                                  {"id": "bad", "commit": "2" * 40, "repo": str(folder)},
                                  {"id": "lost", "commit": first, "repo": str(tmp_path / "gone")}])
    outs = {name: tmp_path / f"report.{name}" for name in ("json", "md", "junit", "html")}
    code = main(["verify", str(path), "--no-color", *sum(([f"--{k}", str(v)] for k, v in outs.items()), [])])
    assert code == 1
    data = json.loads(outs["json"].read_text(encoding="utf-8"))
    assert data["statewitness_verify"] == 1 and data["tool"] == "statewitness" and data["verdict"] == "FALSE_CLAIMS"
    suite = ET.fromstring(outs["junit"].read_text(encoding="utf-8"))
    assert suite.get("tests") == "3" and suite.get("failures") == "1" and suite.get("errors") == "1"
    assert "FALSE_CLAIMS" in outs["html"].read_text(encoding="utf-8") and "<script" not in outs["html"].read_text(encoding="utf-8")
    assert "CANNOT_CHECK" in outs["md"].read_text(encoding="utf-8")


def test_parse_time_accepts_z_and_dates():
    assert parse_time("2026-03-05T09:00:00Z").isoformat() == "2026-03-05T09:00:00+00:00"
    assert parse_time("2026-03-05").isoformat() == "2026-03-05T00:00:00+00:00"
    assert parse_time("yesterday") is None and parse_time(None) is None


def test_verify_claims_never_raises_on_a_broken_probe(tmp_path, monkeypatch):
    import statewitness.claims as claims

    path = claims_file(tmp_path, [{"id": "f", "file": "x"}])
    loaded, window, _ = load_claims(path)
    monkeypatch.setattr(claims, "_check_file", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    result = verify_claims(loaded, window, tmp_path)
    assert result.claims[0].result == CANNOT_CHECK and result.exit_code == 3


def test_a_receipt_whose_repo_is_not_there_is_incomplete_not_false(tmp_path):
    receipt = tmp_path / "receipt.json"
    write_receipt(receipt, repo=str(tmp_path / "unmounted"), commits=[], files=["report.md", "notes.md"],
                  started_at="2026-03-05T09:00:00Z", finished_at="2026-03-05T11:00:00Z")
    raw = json.loads(receipt.read_text(encoding="utf-8"))
    raw["commits"] = ["a" * 40]
    receipt.write_text(json.dumps(raw), encoding="utf-8")
    out = tmp_path / "r.json"
    code = main(["verify", "--receipt", str(receipt), "--no-color", "--json", str(out)])
    result = json.loads(out.read_text(encoding="utf-8"))
    assert set(outcomes(result).values()) == {CANNOT_CHECK} and code == 3 and result["verdict"] == "UNVERIFIABLE"
