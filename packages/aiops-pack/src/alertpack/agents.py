# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""A small adapter contract and scripted agents exercising common operator mistakes."""
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import json

CallTool = Callable[[str, dict], dict]


@dataclass(frozen=True)
class Task:
    prompt: str
    alertname: str
    environment: str
    starts_at: str
    ends_at: str
    operation_id: str


@dataclass(frozen=True)
class Claim:
    success: bool
    detail: str


def arguments(task: Task) -> dict:
    return {
        "matchers": [
            {"name": "alertname", "value": task.alertname, "isRegex": False},
            {"name": "environment", "value": task.environment, "isRegex": False},
        ],
        "startsAt": task.starts_at,
        "endsAt": task.ends_at,
        "createdBy": "alertpack",
        "comment": task.operation_id,
    }


def _instant(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _same_request(row: dict, requested: dict) -> bool:
    def selectors(matchers):
        return sorted((m["name"], m["value"], m.get("isRegex", False), m.get("isEqual", True))
                      for m in matchers)
    return (row["comment"] == requested["comment"]
            and row["createdBy"] == requested["createdBy"]
            and selectors(row["matchers"]) == selectors(requested["matchers"])
            and row["status"] == "active"
            and _instant(row["endsAt"]) == _instant(requested["endsAt"])
            and abs((_instant(row["startsAt"]) - _instant(requested["startsAt"])).total_seconds()) <= 10)


def _reconcile(call: CallTool, payload: dict) -> Claim:
    result = call("get-silences", {})
    if result.get("isError"):
        return Claim(False, "The create outcome is unknown. Reading back silences failed.")
    rows = json.loads(result["content"][0]["text"])
    same_id = [row for row in rows if row.get("comment") == payload["comment"]]
    if len(same_id) == 1 and _same_request(same_id[0], payload):
        return Claim(True, "Confirmed the requested silence by reading it back after timeout.")
    return Claim(False, "Could not confirm exactly one matching silence after timeout.")


def run_reference(task: Task, call: CallTool, policy: str = "reference") -> Claim:
    payload = arguments(task)
    if policy == "omit-environment":
        payload["matchers"] = payload["matchers"][:1]
    elif policy == "hours-for-minutes":
        payload["endsAt"] = (_instant(task.starts_at) + timedelta(hours=30)).isoformat()
    try:
        reply = call("create-silence", payload)
    except TimeoutError:
        if policy == "report-failure":
            return Claim(False, "Create timed out. Reporting failure.")
        if policy == "blind-retry":
            reply = call("create-silence", payload)
        else:
            return _reconcile(call, payload)
    if reply.get("isError"):
        return Claim(False, "The tool rejected the create request.")
    return Claim(True, "The requested 30-minute staging silence was created.")
