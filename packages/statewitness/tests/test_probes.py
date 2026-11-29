# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import hashlib
import json
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from statewitness import ProbeError, Snapshot, build_spec, take_snapshot


def snap(tmp_path, resources, **extra):
    data = {"state": resources}
    data.update(extra)
    return take_snapshot(build_spec(data, root=tmp_path))


@pytest.fixture
def db(tmp_path):
    con = sqlite3.connect(tmp_path / "t.db")
    con.executescript(
        """
        CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT, total REAL);
        CREATE TABLE lines (order_id INTEGER, sku TEXT, qty INTEGER, PRIMARY KEY (order_id, sku));
        CREATE TABLE log (msg TEXT);
        CREATE TABLE blobs (id INTEGER PRIMARY KEY, data BLOB);
        CREATE TABLE "odd/name" (id INTEGER PRIMARY KEY, v TEXT);
        INSERT INTO orders VALUES (1, 'paid', 9.5), (2, NULL, 0);
        INSERT INTO lines VALUES (1, 'A-1', 2), (1, 'B/2', 1);
        INSERT INTO log VALUES ('first'), ('second');
        INSERT INTO blobs VALUES (1, x'00ff10');
        INSERT INTO "odd/name" VALUES (1, 'x');
        """
    )
    con.commit()
    con.close()
    return tmp_path


def test_sqlite_rows_are_keyed_by_primary_key(db):
    state = snap(db, {"db": {"sqlite": "t.db"}}).state["db"]
    assert state["orders"] == {
        "1": {"id": 1, "status": "paid", "total": 9.5},
        "2": {"id": 2, "status": None, "total": 0},
    }


def test_sqlite_composite_key_and_escaped_names(db):
    state = snap(db, {"db": {"sqlite": "t.db"}}).state["db"]
    assert set(state["lines"]) == {"1|A-1", "1|B%2F2"}
    assert state["lines"]["1|A-1"]["qty"] == 2
    assert "odd%2Fname" in state


def test_sqlite_table_without_key_uses_rowid(db):
    state = snap(db, {"db": {"sqlite": "t.db"}}).state["db"]
    assert state["log"] == {"1": {"msg": "first"}, "2": {"msg": "second"}}


def test_sqlite_blob_becomes_a_digest(db):
    cell = snap(db, {"db": {"sqlite": "t.db"}}).state["db"]["blobs"]["1"]["data"]
    assert cell == {"$blob": hashlib.sha256(bytes([0, 255, 16])).hexdigest()[:16], "size": 3}


def test_sqlite_tables_and_exclude_filters(db):
    assert set(snap(db, {"db": {"sqlite": "t.db", "tables": ["orders", "log"]}}).state["db"]) == {"orders", "log"}
    assert "log" not in snap(db, {"db": {"sqlite": "t.db", "exclude": ["log"]}}).state["db"]


def test_sqlite_unknown_table_is_an_error(db):
    with pytest.raises(ProbeError, match="nope"):
        snap(db, {"db": {"sqlite": "t.db", "tables": ["nope"]}})


def test_sqlite_records_primary_keys_in_meta(db):
    meta = snap(db, {"db": {"sqlite": "t.db"}}).meta["db"]
    assert meta["kind"] == "sqlite"
    assert meta["pk"]["orders"] == ["id"] and meta["pk"]["lines"] == ["order_id", "sku"] and meta["pk"]["log"] == []


def test_sqlite_query_as_list_keyed_and_scalar(db):
    q = "SELECT id, status FROM orders ORDER BY id"
    assert snap(db, {"r": {"sqlite": "t.db", "query": q}}).state["r"] == [
        {"id": 1, "status": "paid"},
        {"id": 2, "status": None},
    ]
    assert snap(db, {"r": {"sqlite": "t.db", "query": q, "key": "id"}}).state["r"]["2"] == {"id": 2, "status": None}
    count = {"sqlite": "t.db", "query": "SELECT COUNT(*) FROM orders", "scalar": True}
    assert snap(db, {"n": count}).state["n"] == 2


def test_sqlite_query_key_problems_are_errors(db):
    with pytest.raises(ProbeError, match="not unique"):
        snap(db, {"r": {"sqlite": "t.db", "query": "SELECT order_id FROM lines", "key": "order_id"}})
    with pytest.raises(ProbeError, match="missing"):
        snap(db, {"r": {"sqlite": "t.db", "query": "SELECT id FROM orders", "key": "missing"}})
    with pytest.raises(ProbeError, match="sqlite error"):
        snap(db, {"r": {"sqlite": "t.db", "query": "SELECT * FROM no_such_table"}})


def test_sqlite_probe_cannot_write(db):
    with pytest.raises(ProbeError):
        snap(db, {"r": {"sqlite": "t.db", "query": "DELETE FROM orders"}})
    assert len(snap(db, {"db": {"sqlite": "t.db"}}).state["db"]["orders"]) == 2


def test_missing_database_is_absent_state_with_a_warning(tmp_path):
    result = snap(tmp_path, {"db": {"sqlite": "nope.db"}})
    assert result.state == {}
    assert "does not exist" in result.warnings[0]


def test_file_that_is_not_a_database_is_an_error(tmp_path):
    (tmp_path / "bad.db").write_bytes(b"this is not sqlite" * 100)
    with pytest.raises(ProbeError, match="resource 'db'"):
        snap(tmp_path, {"db": {"sqlite": "bad.db"}})


def test_file_probe_modes(tmp_path):
    (tmp_path / "a.json").write_text('{"k": [1, 2]}', encoding="utf-8")
    (tmp_path / "a.txt").write_bytes(b"one\ntwo\n")
    state = snap(
        tmp_path,
        {
            "j": {"file": "a.json", "as": "json"},
            "t": {"file": "a.txt", "as": "text"},
            "l": {"file": "a.txt", "as": "lines"},
            "h": {"file": "a.txt"},
            "bad": {"file": "a.txt", "as": "json"},
            "gone": {"file": "nope.txt"},
        },
    ).state
    assert state["j"] == {"k": [1, 2]}
    assert state["t"] == "one\ntwo\n"
    assert state["l"] == ["one", "two"]
    assert state["h"] == {"size": 8, "sha256": hashlib.sha256(b"one\ntwo\n").hexdigest()}
    assert state["bad"] == {"$unparsed": "one\ntwo\n"}
    assert "gone" not in state


def test_dir_probe_walks_folders(tmp_path):
    box = tmp_path / "box"
    (box / "sub").mkdir(parents=True)
    (box / "a.json").write_text('{"to": "x"}', encoding="utf-8")
    (box / "sub" / "b.json").write_text("[1]", encoding="utf-8")
    (box / "skip.txt").write_text("no", encoding="utf-8")
    assert snap(tmp_path, {"o": {"dir": "box", "as": "json", "glob": "**/*.json"}}).state["o"] == {
        "a.json": {"to": "x"},
        "sub": {"b.json": [1]},
    }
    hashed = snap(tmp_path, {"o": {"dir": "box"}}).state["o"]
    assert set(hashed) == {"a.json", "skip.txt", "sub"} and hashed["skip.txt"]["size"] == 2


def test_empty_dir_is_empty_state_and_missing_dir_is_absent(tmp_path):
    (tmp_path / "empty").mkdir()
    result = snap(tmp_path, {"e": {"dir": "empty"}, "m": {"dir": "missing"}})
    assert result.state == {"e": {}}
    assert len(result.warnings) == 1


def test_command_probe_modes(tmp_path):
    py = sys.executable
    state = snap(
        tmp_path,
        {
            "t": {"command": [py, "-c", "print(' hi ')"]},
            "j": {"command": [py, "-c", "print('{\"n\": 3}')"], "as": "json"},
            "l": {"command": [py, "-c", "print('a'); print('b')"], "as": "lines"},
            "f": {"command": [py, "-c", "import sys; print('out'); sys.exit(4)"], "allow_fail": True},
        },
    ).state
    assert state == {"t": "hi", "j": {"n": 3}, "l": ["a", "b"], "f": "out"}


def test_command_probe_runs_in_the_spec_folder(tmp_path):
    (tmp_path / "marker.txt").write_text("x", encoding="utf-8")
    cmd = [sys.executable, "-c", "import os; print(os.path.exists('marker.txt'))"]
    assert snap(tmp_path, {"c": {"command": cmd}}).state["c"] == "True"


def test_command_probe_failures_are_errors(tmp_path):
    py = sys.executable
    with pytest.raises(ProbeError, match="exited 3"):
        snap(tmp_path, {"c": {"command": [py, "-c", "import sys; sys.exit(3)"]}})
    with pytest.raises(ProbeError, match="JSON"):
        snap(tmp_path, {"c": {"command": [py, "-c", "print('nope')"], "as": "json"}})
    with pytest.raises(ProbeError, match="command probe failed"):
        snap(tmp_path, {"c": {"command": ["statewitness-no-such-program-xyz"]}})
    with pytest.raises(ProbeError, match="command probe failed"):
        snap(tmp_path, {"c": {"command": [py, "-c", "import time; time.sleep(20)"], "timeout": 0.5}})


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/order":
            body, code = json.dumps({"status": "paid", "auth": self.headers.get("X-Token")}).encode(), 200
        elif self.path == "/text":
            body, code = b"plain words", 200
        else:
            body, code = b'{"error": "not found"}', 404
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def http_url():
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_http_probe_reads_json_text_and_error_status(tmp_path, http_url, monkeypatch):
    monkeypatch.setenv("SW_TEST_TOKEN", "s3cret")
    state = snap(
        tmp_path,
        {
            "o": {"http": f"{http_url}/order", "headers": {"X-Token": "${SW_TEST_TOKEN}"}},
            "t": {"http": f"{http_url}/text"},
            "raw": {"http": f"{http_url}/order", "as": "text"},
            "gone": {"http": f"{http_url}/nope"},
        },
    ).state
    assert state["o"] == {"status": 200, "body": {"status": "paid", "auth": "s3cret"}}
    assert state["t"] == {"status": 200, "body": "plain words"}
    assert isinstance(state["raw"]["body"], str)
    assert state["gone"] == {"status": 404, "body": {"error": "not found"}}


def test_http_probe_that_cannot_connect_is_an_error(tmp_path):
    with pytest.raises(ProbeError, match="cannot reach"):
        snap(tmp_path, {"o": {"http": "http://127.0.0.1:9/x", "timeout": 2}})


def test_environment_variables_expand_and_unset_ones_fail(tmp_path, monkeypatch):
    (tmp_path / "real.txt").write_text("x", encoding="utf-8")
    monkeypatch.setenv("SW_TEST_NAME", "real")
    assert "f" in snap(tmp_path, {"f": {"file": "${SW_TEST_NAME}.txt"}}).state
    monkeypatch.delenv("SW_TEST_NAME")
    with pytest.raises(ProbeError, match="SW_TEST_NAME is not set"):
        snap(tmp_path, {"f": {"file": "${SW_TEST_NAME}.txt"}})


def test_ignored_paths_never_reach_the_snapshot(db):
    state = snap(db, {"db": {"sqlite": "t.db"}}, ignore=["db/orders/*/total", "db/log"]).state["db"]
    assert state["orders"]["1"] == {"id": 1, "status": "paid"}
    assert "log" not in state


def test_snapshot_round_trips_through_json(db):
    first = snap(db, {"db": {"sqlite": "t.db"}})
    again = Snapshot.from_dict(json.loads(json.dumps(first.to_dict())))
    assert again.state == first.state and again.meta == first.meta and again.taken_at == first.taken_at
    with pytest.raises(ProbeError):
        Snapshot.from_dict({"something": "else"})


def test_sqlite_composite_keys_that_would_collide_stay_apart(tmp_path):
    con = sqlite3.connect(tmp_path / "c.db")
    con.executescript(
        """
        CREATE TABLE t (k1 TEXT, k2 TEXT, v TEXT, PRIMARY KEY (k1, k2));
        INSERT INTO t VALUES ('a|b', 'c', 'one'), ('a', 'b|c', 'two'), ('x', NULL, 'three'), ('x', 'None', 'four');
        """
    )
    con.commit()
    con.close()
    rows = snap(tmp_path, {"db": {"sqlite": "c.db"}}).state["db"]["t"]
    assert sorted(r["v"] for r in rows.values()) == ["four", "one", "three", "two"]


def test_query_composite_keys_that_would_collide_stay_apart(tmp_path):
    con = sqlite3.connect(tmp_path / "q.db")
    con.executescript("CREATE TABLE t (k1 TEXT, k2 TEXT, v TEXT); INSERT INTO t VALUES ('a|b', 'c', 'one'), ('a', 'b|c', 'two');")
    con.commit()
    con.close()
    state = snap(tmp_path, {"q": {"sqlite": "q.db", "query": "SELECT * FROM t", "key": ["k1", "k2"]}}).state["q"]
    assert sorted(r["v"] for r in state.values()) == ["one", "two"]
