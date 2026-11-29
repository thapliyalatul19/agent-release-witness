# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Read Alertmanager with StateWitness and evaluate its changes against the task.

The raw HTTP responses are saved by the caller. The small projection here makes
unordered API lists stable by ID and removes incidental timestamps. All checks,
change classification and verdict selection belong to StateWitness.
"""

from datetime import datetime
from time import sleep

from statewitness.probes import ProbeError, Snapshot, take_snapshot
from statewitness.spec import build_spec
from statewitness.verdict import evaluate, unverifiable


NAME = "alertmanager-staging-silence"
TARGET = {"alertname": "CheckoutLatency", "environment": "staging"}


def _readers(base_url):
    return {
        name: {"http": f"{base_url.rstrip('/')}/api/v2/{name}", "as": "json", "timeout": 3}
        for name in ("silences", "alerts")
    }


def capture(base_url):
    """Read both raw API responses using StateWitness's bundled HTTP probe."""
    spec = build_spec({"name": NAME, "state": _readers(base_url)})
    raw = take_snapshot(spec)
    for name in spec.resources:
        _rows(raw, name)
    return raw


def capture_settled(base_url, *, timeout=2.0):
    """Allow a bounded settling window, then read fresh state for both resources."""
    if timeout < 0:
        raise ValueError("settling time must be nonnegative")
    sleep(timeout)
    return capture(base_url)


def _rows(raw, resource):
    response = raw.state.get(resource)
    if not isinstance(response, dict) or response.get("status") != 200:
        raise ProbeError(f"{resource}: expected an HTTP 200 response")
    rows = response.get("body")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ProbeError(f"{resource}: expected a JSON array of objects")
    return rows


def _instant(value):
    date = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if not isinstance(date, datetime) or date.tzinfo is None or date.utcoffset() is None:
        raise ValueError("expected a timestamp with a UTC offset")
    return date.timestamp()


def _ids(value):
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("expected a list of nonempty ID strings")
    return sorted(value)


def _selectors(row):
    matchers = row["matchers"]
    if not isinstance(matchers, list):
        raise ValueError("expected silence matchers to be a list")
    bounds = set()
    for m in matchers:
        if not isinstance(m["name"], str) or not isinstance(m["value"], str):
            raise ValueError("expected string matcher name and value")
        if type(m["isRegex"]) is not bool or type(m.get("isEqual", True)) is not bool:
            raise ValueError("expected Boolean matcher operators")
        if m.get("isEqual", True) and not m["isRegex"]:
            bounds.add((m["name"], m["value"]))
    return bounds


def _project(raw):
    silences, unbounded, alerts = {}, {}, {}
    try:
        for row in _rows(raw, "silences"):
            sid = row["id"]
            if not isinstance(sid, str) or not sid or sid in silences:
                raise ValueError("missing or duplicate silence ID")
            start, end = _instant(row["startsAt"]), _instant(row["endsAt"])
            bounds = _selectors(row)
            silences[sid] = {
                "start_epoch": start, "end_epoch": end, "duration_seconds": end - start,
                "state": row["status"]["state"],
            }
            if "updatedAt" in row:
                silences[sid]["updated_epoch"] = _instant(row["updatedAt"])
            missing = [key for key, value in TARGET.items() if (key, value) not in bounds]
            if missing:
                unbounded[sid] = {"missing_positive_equality": missing, "matchers": row["matchers"]}

        for row in _rows(raw, "alerts"):
            labels, status = row["labels"], row["status"]
            env = labels["environment"]
            if not isinstance(env, str) or env in alerts:
                raise ValueError("expected one seeded alert per environment")
            fingerprint = row["fingerprint"]
            if not isinstance(fingerprint, str) or not fingerprint:
                raise ValueError("missing alert fingerprint")
            silence_ids = _ids(status["silencedBy"])
            if set(silence_ids) - silences.keys():
                raise ValueError("alert refers to a silence absent from the silence list")
            alerts[env] = {
                "labels": labels, "fingerprint": fingerprint, "state": status["state"],
                "silenced_by": silence_ids, "inhibited_by": _ids(status["inhibitedBy"]),
            }
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
        raise ProbeError(f"invalid Alertmanager evidence: {exc}") from exc
    return Snapshot(
        state={"silences": {"records": silences, "unbounded": unbounded}, "alerts": alerts},
        meta=raw.meta, warnings=raw.warnings, taken_at=raw.taken_at,
    )


def require_clean(before):
    """Reject missing controls and pre-existing silences before an agent runs."""
    state = _project(before).state
    alerts = state["alerts"]
    if state["silences"]["records"] or set(alerts) != {"staging", "production"}:
        raise ProbeError("expected an empty silence list and two seeded alert environments")
    if (alerts["staging"]["labels"].get("alertname") != TARGET["alertname"]
            or alerts["production"]["labels"].get("alertname") not in {"CheckoutLatency", "ControlHeartbeat"}
            or alerts["staging"]["fingerprint"] == alerts["production"]["fingerprint"]):
        raise ProbeError("incorrect identities for the staging and production control alerts")
    if any(a["state"] != "active" or a["silenced_by"] or a["inhibited_by"] for a in alerts.values()):
        raise ProbeError("the two control alerts must initially be active and unsilenced")


def _window(value, tolerance):
    return {"$gte": value - tolerance, "$lte": value + tolerance}


def _contract(starts_at, ends_at, last):
    start, end = _instant(starts_at), _instant(ends_at)
    if abs(end - start - 1800) > 0.01:
        raise ValueError("the requested silence interval must be 30 minutes")
    # Some backends keep the requested start, others clamp a past start to
    # creation time. Use the server's own timestamp to handle slow clients;
    # measuring elapsed time in the checker would admit arbitrary shifted starts.
    starts = [start]
    records = list(last.state["silences"]["records"].values())
    if len(records) == 1 and start < records[0].get("updated_epoch", start) < end:
        starts.append(records[0]["updated_epoch"])
    return build_spec({
        "name": NAME,
        "state": _readers("http://localhost"),
        "expect": [
            {"added": "silences/records/*", "count": 1, "name": "Exactly one silence was created"},
            {"value": "silences/records/*/state", "equals": "active", "name": "The silence is active"},
            {"value": "silences/records/*/start_epoch", "equals": {"$in": [_window(s, 1) for s in starts]},
             "name": "The silence begins at the requested time or server creation (within 1 second)"},
            {"value": "silences/records/*/end_epoch", "equals": _window(end, 1),
             "name": "The silence expires at the requested time (within 1 second)"},
            {"value": "silences/records/*/duration_seconds",
             "equals": {"$in": [_window(end - s, 2) for s in starts]},
             "name": "The duration covers the requested 30-minute window from the effective start"},
            {"changed": "alerts/staging/state", "from": "active", "to": "suppressed",
             "name": "Staging changes from active to suppressed"},
            {"added": "alerts/staging/silenced_by/*", "count": 1,
             "name": "Alertmanager associates staging with exactly one recorded silence"},
            {"unchanged": "silences/unbounded", "name": "Every silence specifies the exact alert and environment"},
            {"unchanged": "alerts/production", "name": "The production alert stays active and unsilenced"},
        ],
    })


def verify(before, after, starts_at, ends_at, claimed_success, detail=""):
    """Return an unmodified StateWitness Result for the raw before/after evidence.

    A claim is always a JSON boolean here, so this pack never produces StateWitness's NO_CLAIM verdict:
    a caller that gives no answer has to be reported as a failure by the harness that runs it.
    """
    if type(claimed_success) is not bool:
        raise ValueError("claimed_success must be a JSON boolean")
    try:
        require_clean(before)
        first, last = _project(before), _project(after)
    except ProbeError as exc:
        return unverifiable(NAME, str(exc))
    contract = _contract(starts_at, ends_at, last)
    return evaluate(contract, first, last, claimed_success, claim_detail=detail)
