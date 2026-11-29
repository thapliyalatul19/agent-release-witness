# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Disposable local test fixture for the silence scenarios; no upstream binaries run."""

import hashlib
import json
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def _time(value):
    if not isinstance(value, str):
        raise ValueError("expected an ISO 8601 timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamps require a timezone")
    return parsed


def _now():
    return datetime.now(timezone.utc)


def _matches(labels, matcher):
    equal = labels.get(matcher["name"], "") == matcher["value"]
    return equal == matcher["isEqual"]


class _State:
    def __init__(self):
        self.alerts = {}
        self.silences = {}

    def seed(self, rows):
        if not isinstance(rows, list):
            raise ValueError("expected an array of alerts")
        validated = {}
        for row in rows:
            labels = row["labels"]
            if not isinstance(labels, dict) or not labels:
                raise ValueError("expected nonempty labels")
            key = json.dumps(labels, separators=(",", ":"), sort_keys=True).encode()
            fingerprint = hashlib.sha256(key).hexdigest()[:16]
            for field in ("startsAt", "endsAt"):
                if field in row:
                    _time(row[field])
            validated[fingerprint] = {**row, "fingerprint": fingerprint}
        self.alerts.update(validated)

    def create(self, data):
        if "id" in data:
            raise ValueError("the fixture supports creating new silences only")
        starts = data.get("startsAt", _now().isoformat())
        ends = data["endsAt"]
        if _time(ends) <= _time(starts):
            raise ValueError("endsAt must be later than startsAt")
        matchers = []
        for raw in data["matchers"]:
            if raw.get("isRegex", False) is not False:
                raise ValueError("the fixture supports literal matchers only")
            equal = raw.get("isEqual", True)
            if not isinstance(equal, bool) or not all(
                isinstance(raw[k], str) for k in ("name", "value")
            ):
                raise ValueError("invalid literal matcher")
            matchers.append({"name": raw["name"], "value": raw["value"],
                             "isRegex": False, "isEqual": equal})
        if not matchers or all(_matches({}, m) for m in matchers):
            raise ValueError("at least one matcher must exclude the empty value")
        # Sequential fixture IDs make before/after reports easier to compare.
        ident = str(uuid.UUID(int=len(self.silences) + 1))
        record = {"id": ident, "matchers": matchers, "startsAt": starts,
                  "endsAt": ends, "comment": data["comment"],
                  "createdBy": data["createdBy"], "updatedAt": _now().isoformat()}
        self.silences[ident] = record
        return {"silenceID": ident}

    def silence_rows(self):
        rows = []
        now = _now()
        for silence in self.silences.values():
            state = "active"
            if now < _time(silence["startsAt"]):
                state = "pending"
            elif now >= _time(silence["endsAt"]):
                state = "expired"
            rows.append({**silence, "status": {"state": state}})
        return rows

    def alert_rows(self):
        rows = []
        active = [s for s in self.silence_rows() if s["status"]["state"] == "active"]
        for alert in self.alerts.values():
            if "endsAt" in alert and _time(alert["endsAt"]) <= _now():
                continue
            matching = [
                s["id"] for s in active if all(_matches(alert["labels"], m) for m in s["matchers"])
            ]
            status = {"state": "suppressed" if matching else "active",
                      "silencedBy": matching, "inhibitedBy": []}
            rows.append({**alert, "status": status})
        return rows


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, value):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path)
        if path.query:
            self._send(400, {"error": "this fixture supports unfiltered reads only"})
        elif path.path == "/api/v2/silences":
            self._send(200, self.server.state.silence_rows())
        elif path.path == "/api/v2/alerts":
            self._send(200, self.server.state.alert_rows())
        else:
            self._send(404, {"error": "unknown fixture endpoint"})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 1024 * 1024:
                raise ValueError("expected a JSON body of at most 1 MiB")
            body = json.loads(self.rfile.read(length))
            if self.path == "/api/v2/alerts":
                self.server.state.seed(body)
                self._send(200, {})
            elif self.path == "/api/v2/silences":
                self._send(200, self.server.state.create(body))
            else:
                self._send(404, {"error": "unknown fixture endpoint"})
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            self._send(400, {"error": str(exc)})


class _FixtureBackend:
    def __init__(self, url):
        self.url = url

    def call(self, tool, args):
        if tool == "create-silence":
            request = Request(self.url + "/api/v2/silences", data=json.dumps(args).encode(),
                              headers={"Content-Type": "application/json"}, method="POST")
        elif tool == "get-silences" and not args:
            request = Request(self.url + "/api/v2/silences")
        else:
            raise ValueError(f"unsupported fixture tool or arguments: {tool}")
        try:
            with urlopen(request, timeout=5) as response:
                result = json.load(response)
        except HTTPError as exc:
            with exc:
                return {"isError": True, "content": [{"type": "text", "text": exc.read().decode()}]}
        if tool == "create-silence":
            text = f"Successfully created silence with ID: {result['silenceID']}"
        else:
            fields = ("id", "createdBy", "comment", "startsAt", "endsAt", "matchers")
            formatted = [{**{k: row[k] for k in fields}, "status": row["status"]["state"]}
                         for row in result]
            text = json.dumps(formatted, indent=2)
        return {"content": [{"type": "text", "text": text}]}


@contextmanager
def fixture_backend():
    """Yield an isolated backend, binding an ephemeral port on IPv4 loopback."""
    with HTTPServer(("127.0.0.1", 0), _Handler) as server:
        server.state = _State()
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield _FixtureBackend(f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
            worker.join()
