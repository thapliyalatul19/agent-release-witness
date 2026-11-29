# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Readers: one per evidence format.

Each reader turns a tool's own result file into an :class:`Evidence`. The
field names here were taken from real output files of each tool, and the
tests run every reader against those files.

A reader copies verdicts, codes, names and counts. It does not copy recorded
values (database rows, call arguments, tool results), so a GateWitness report
is no more sensitive than the summary line of the tool that wrote the file.
"""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from .model import INCONCLUSIVE, OK, RANK, Evidence, EvidenceError, Finding

MAX_BYTES = 50 * 1024 * 1024
MESSAGE_LIMIT = 240


def _clip(text: Any, limit: int = MESSAGE_LIMIT) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _when(value: Any) -> Optional[datetime]:
    """Parse an ISO 8601 time. Anything else gives None."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def _need(data: dict, key: str, kinds: tuple, what: str) -> Any:
    value = data.get(key)
    if not isinstance(value, kinds):
        raise EvidenceError(f"{what}: field `{key}` is missing or has the wrong type")
    return value


# --------------------------------------------------------------- StateWitness

_SW_HIGH = ("FALSE_SUCCESS", "SIDE_EFFECTS", "FALSE_FAILURE", "DIRTY_FAILURE")


def _is_statewitness(data: Any) -> bool:
    return isinstance(data, dict) and ("statewitness_result" in data or "statewitness_verify" in data
                                       or "statewitness_claims" in data)


def _read_claims(data: dict) -> Evidence:
    """A result of `statewitness claims`: a run's final answer checked against its own session transcript.

    A CONTRADICTED claim (the run's last relevant result failed) and a CITES_EXISTING claim (a commit the run
    did not make) block. A claim with no evidence in the transcript (NO_EVIDENCE) or one that could not be
    classified (UNCLASSIFIABLE) is incomplete evidence: the check is INCONCLUSIVE, never a pass and never
    proof of a fault. A result with no checkable claim (NO_CLAIM) is INCONCLUSIVE as well.
    """
    what = "StateWitness claims result"
    verdict = _need(data, "verdict", (str,), what)
    claims = _need(data, "claims", (list,), what)
    findings: List[Finding] = []
    blocking_seen = 0
    incomplete = 0
    for item in claims:
        if not isinstance(item, dict):
            raise EvidenceError(f"{what}: a claim is not an object")
        outcome = item.get("verdict")
        if outcome == "SUPPORTED":
            continue
        where = item.get("claim") if isinstance(item.get("claim"), dict) else {}
        subject = f"{where.get('file', '')}:{where.get('line', '')}"
        line = _clip(f"{item.get('kind') or 'claim'}/{item.get('subtype') or ''}: {item.get('reason') or outcome}", 400)
        if outcome in ("CONTRADICTED", "CITES_EXISTING"):
            blocking_seen += 1
            if blocking_seen <= 50:  # a survey can hold thousands; the count stays exact in the summary
                findings.append(Finding("CLAIM_CONTRADICTED" if outcome == "CONTRADICTED" else "CLAIM_NOT_THIS_RUN", "high", line, subject))
        else:
            incomplete += 1  # NO_EVIDENCE, UNCLASSIFIABLE, or an outcome this version does not know
    headline = str(data.get("headline") or verdict)
    if blocking_seen > 50:
        headline += f" ({blocking_seen} blocking claims; the first 50 are listed)"
    status = INCONCLUSIVE if (incomplete or verdict not in ("VERIFIED", "CONTRADICTED", "UNVERIFIABLE")) else OK
    if verdict in ("NO_CLAIM", "UNVERIFIABLE"):
        status = INCONCLUSIVE
    return Evidence(
        kind="statewitness",
        path="",
        status=status,
        verdict=verdict,
        summary=headline,
        findings=findings,
        subject=str(data.get("source") or ""),
        generated_at=_when(data.get("checked_at")),
    )


def _read_verify(data: dict) -> Evidence:
    """A result of `statewitness verify`: claims checked after the fact.

    Any FALSE claim, and any claim that is true but was not made by this run, blocks.
    A claim that could not be checked is incomplete evidence: the check is INCOMPLETE,
    never a pass, and never proof of a fault.
    """
    what = "StateWitness verify result"
    verdict = _need(data, "verdict", (str,), what)
    claims = _need(data, "claims", (list,), what)
    findings: List[Finding] = []
    cannot = 0
    for item in claims:
        if not isinstance(item, dict):
            raise EvidenceError(f"{what}: a claim is not an object")
        outcome = item.get("result")
        subject = str(item.get("id") or "")
        line = _clip(f"{item.get('subject') or item.get('kind') or 'claim'}: {item.get('reason') or outcome}", 400)
        if outcome == "FALSE":
            findings.append(Finding("CLAIM_FALSE", "high", line, subject))
        elif outcome == "TRUE_BUT_NOT_THIS_RUN":
            findings.append(Finding("CLAIM_NOT_THIS_RUN", "high", line, subject))
        elif outcome != "TRUE":
            cannot += 1  # CANNOT_CHECK, or a result this version does not know
    status = INCONCLUSIVE if (cannot or verdict not in ("VERIFIED", "FALSE_CLAIMS")) else OK
    headline = str(data.get("headline") or verdict)
    return Evidence(
        kind="statewitness",
        path="",
        status=status,
        verdict=verdict,
        summary=headline,
        findings=findings,
        subject=str(data.get("source") or ""),
        generated_at=_when(data.get("checked_at")),
    )


def _read_statewitness(data: dict) -> Evidence:
    if "statewitness_verify" in data:
        return _read_verify(data)
    if "statewitness_claims" in data:
        return _read_claims(data)
    what = "StateWitness result"
    verdict = _need(data, "verdict", (str,), what)
    headline = str(data.get("headline") or "")
    spec = str(data.get("spec") or "")
    checks = data.get("checks") if isinstance(data.get("checks"), list) else []
    failed = [str(c.get("name")) for c in checks if isinstance(c, dict) and c.get("ok") is False]
    message = headline or verdict
    if failed:
        message += " Failed checks: " + "; ".join(failed[:5])
        if len(failed) > 5:
            message += f"; and {len(failed) - 5} more"
    findings: List[Finding] = []
    status = OK
    if verdict == "VERIFIED":
        pass
    elif verdict in _SW_HIGH:
        findings.append(Finding(verdict, "high", _clip(message, 400), spec))
    elif verdict == "HONEST_FAILURE":
        findings.append(Finding(verdict, "medium", _clip(message, 400), spec))
    else:
        # NO_CLAIM (the run gave no answer, so there is no claim to check the state against),
        # UNVERIFIABLE, or a verdict this version does not know. None of them is a pass, and none
        # is proof of a fault: the check is incomplete, so the result is INCONCLUSIVE.
        status = INCONCLUSIVE
    return Evidence(
        kind="statewitness",
        path="",
        status=status,
        verdict=verdict,
        summary=headline or verdict,
        findings=findings,
        subject=spec,
        generated_at=_when(data.get("started_at")),
    )


# --------------------------------------------------------------- GrantWitness


def _is_grantwitness(data: Any) -> bool:
    return isinstance(data, dict) and data.get("tool") == "grantwitness"


def _read_grantwitness(data: dict) -> Evidence:
    what = "GrantWitness audit"
    verdict = _need(data, "verdict", (str,), what)
    raw = _need(data, "findings", (list,), what)
    findings = []
    for item in raw:
        if not isinstance(item, dict):
            raise EvidenceError(f"{what}: a finding is not an object")
        severity = item.get("severity")
        findings.append(
            Finding(
                code=str(item.get("code") or "UNKNOWN"),
                # An unknown severity is treated as high. Guessing lower could hide a failure.
                severity=severity if severity in RANK else "high",
                message=_clip(item.get("message") or ""),
                subject=str(item.get("tool") or ""),
                tool_blocked=bool(item.get("gates")),
            )
        )
    status = OK if verdict in ("PASS", "FAIL") else INCONCLUSIVE
    if verdict == "FAIL" and not any(f.tool_blocked or f.severity == "high" for f in findings):
        findings.append(Finding("VERDICT_FAIL", "high", "GrantWitness reported FAIL.", str(data.get("agent") or "")))
    return Evidence(
        kind="grantwitness",
        path="",
        status=status,
        verdict=verdict,
        summary=str(data.get("headline") or verdict),
        findings=findings,
        subject=str(data.get("agent") or ""),
        tool_version=str(data.get("version") or ""),
        generated_at=_when(data.get("generated_at")),
    )


# ---------------------------------------------------------------- CallWitness


def _is_callwitness(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    summary = data.get("summary")
    return (
        isinstance(summary, dict)
        and "regression" in summary
        and "retained" in summary
        and isinstance(data.get("calls"), list)
        and "coverage" in data
    )


def _read_callwitness(data: dict) -> Evidence:
    what = "CallWitness report"
    if data.get("version") != 1:
        raise EvidenceError(f"{what}: only report version 1 is supported, found {data.get('version')!r}")
    summary = _need(data, "summary", (dict,), what)
    calls = _need(data, "calls", (list,), what)
    findings: List[Finding] = []
    regressions = 0
    invalid = 0
    for call in calls:
        if not isinstance(call, dict):
            raise EvidenceError(f"{what}: a call is not an object")
        state = call.get("status")
        tool = str(call.get("tool") or "")
        label = f"{call.get('workflow')} / {call.get('id')}"
        if state == "regression":
            regressions += 1
            issues = call.get("after") if isinstance(call.get("after"), list) else []
            where = ", ".join(
                f"{i.get('path') or '/'} ({i.get('keyword')})" for i in issues if isinstance(i, dict)
            )
            text = f"{label}: `{tool}` passed the old schema and fails the new one"
            findings.append(Finding("CALL_REGRESSION", "high", _clip(text + (f" at {where}." if where else ".")), tool))
        elif state == "baseline_invalid":
            invalid += 1
            findings.append(Finding("BASELINE_INVALID", "low", f"{label}: `{tool}` fails both schemas.", tool))
    declared = summary.get("regression")
    if isinstance(declared, int) and declared != regressions:
        raise EvidenceError(f"{what}: the summary counts {declared} regressions and the call list has {regressions}")
    coverage = data.get("coverage") if isinstance(data.get("coverage"), dict) else {}
    for tool in coverage.get("unobserved_candidate_tools") or []:
        findings.append(Finding("UNOBSERVED_TOOL", "low", f"`{tool}` has no recorded calls, so the upgrade is untested for it.", str(tool)))
    catalog = data.get("catalog") if isinstance(data.get("catalog"), dict) else {}
    for tool in catalog.get("removed") or []:
        findings.append(Finding("TOOL_REMOVED", "medium", f"`{tool}` was removed from the catalog.", str(tool)))
    retained = summary.get("retained") if isinstance(summary.get("retained"), int) else 0
    usable = retained + regressions
    status = OK if usable > 0 else INCONCLUSIVE
    verdict = "BLOCK" if regressions else ("PASS" if usable else "INCONCLUSIVE")
    text = f"{len(calls)} calls, {regressions} regressions, {retained} retained, {invalid} invalid in both"
    if not usable:
        text += ". No call passed the old schema, so nothing was compared"
    return Evidence(kind="callwitness", path="", status=status, verdict=verdict, summary=text + ".", findings=findings)


# ---------------------------------------------------- Agent Incident Forensics

_AIF_SEVERITY = {
    "multiple_records_observed": "high",
    "operation_unconfirmed": "medium",
    "repeated_attempt_number": "medium",
    "span_error": "low",
    "exception_recorded": "low",
    "timeout_recorded": "low",
    "http_error": "low",
}


def _is_forensics(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and "trace_id" in data
        and isinstance(data.get("timeline"), list)
        and isinstance(data.get("findings"), list)
        and "span_count" in data
    )


def _read_forensics(data: dict) -> Evidence:
    what = "Incident Forensics evidence"
    raw = _need(data, "findings", (list,), what)
    trace = str(data.get("trace_id") or "")[:12]
    findings = []
    for item in raw:
        if not isinstance(item, dict):
            raise EvidenceError(f"{what}: a finding is not an object")
        code = str(item.get("code") or "unknown")
        spans = item.get("span_ids") if isinstance(item.get("span_ids"), list) else []
        text = str(item.get("title") or code)
        if spans:
            text += f" ({len(spans)} span{'s' if len(spans) != 1 else ''})"
        findings.append(Finding(code, _AIF_SEVERITY.get(code, "info"), _clip(text), trace))
    operations = data.get("operations") if isinstance(data.get("operations"), list) else []
    outcomes = [str(op.get("outcome")) for op in operations if isinstance(op, dict)]
    if outcomes:
        summary = f"{data.get('span_count')} spans, operation outcomes: {', '.join(outcomes)}."
    else:
        summary = f"{data.get('span_count')} spans, no mapped write operations."
    if "multiple_records_observed" in outcomes:
        verdict = "multiple_records_observed"
    elif "unconfirmed" in outcomes:
        verdict = "unconfirmed"
    elif outcomes:
        verdict = "one_record_observed"
    else:
        verdict = "analyzed"
    return Evidence(
        kind="incident-forensics",
        path="",
        status=OK,
        verdict=verdict,
        summary=summary,
        findings=findings,
        subject=trace,
        tool_version=str(data.get("schema_version") or ""),
    )


# ------------------------------------------------------ AIOps reliability pack


def _is_aiops(data: Any) -> bool:
    return isinstance(data, dict) and "pack_version" in data and isinstance(data.get("trials"), list)


def _read_aiops(data: dict) -> Evidence:
    what = "AIOps pack summary"
    trials = _need(data, "trials", (list,), what)
    findings = []
    matched = 0
    for trial in trials:
        if not isinstance(trial, dict):
            raise EvidenceError(f"{what}: a trial is not an object")
        name = f"{trial.get('case')}--{trial.get('policy')}"
        if trial.get("observed_expected") is True:
            matched += 1
        else:
            text = f"{name}: StateWitness said {trial.get('verdict')}, the pack expected {trial.get('expected')}."
            findings.append(Finding("UNEXPECTED_VERDICT", "high", _clip(text), name))
        if trial.get("fault_required") and not trial.get("fault_activated"):
            findings.append(Finding("FAULT_NOT_ACTIVATED", "medium", f"{name}: the planned fault never fired, so this trial proves less than it claims.", name))
    status = OK if trials else INCONCLUSIVE
    verdict = "INCONCLUSIVE" if not trials else ("PASS" if matched == len(trials) else "FAIL")
    summary = f"{matched} of {len(trials)} trials gave the expected verdict ({data.get('mode')}, {data.get('backend')} backend)."
    return Evidence(
        kind="aiops-pack",
        path="",
        status=status,
        verdict=verdict,
        summary=summary,
        findings=findings,
        subject=str(data.get("adapter") or data.get("mode") or ""),
        tool_version=str(data.get("pack_version") or ""),
    )


# ------------------------------------------------------ generic witness result


def _is_witness(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and "schema_version" in data
        and isinstance(data.get("tool"), str)
        and isinstance(data.get("verdict"), str)
        and isinstance(data.get("findings"), list)
    )


_WITNESS_SEVERITY = {"critical": "high", "error": "high", "warning": "medium", "note": "info"}


def _witness_severity(severity: Any, blocking: Any) -> str:
    """Map a tool's own severity word to ours, and respect its ``blocking`` flag.

    A tool that says ``blocking: true`` blocks. A tool that says ``blocking: false``
    never blocks through this finding, whatever word it used. With no flag, an
    unknown word counts as high: guessing lower could hide a failure.
    """
    mapped = _WITNESS_SEVERITY.get(severity, severity)
    if mapped not in RANK:
        mapped = "high"
    if blocking is True:
        return "high"
    if blocking is False and mapped == "high":
        return "medium"
    return mapped


def _read_witness(data: dict) -> Evidence:
    tool = data["tool"]
    what = f"{tool} result"
    verdict = data["verdict"]
    findings = []
    for item in data["findings"]:
        if not isinstance(item, dict):
            raise EvidenceError(f"{what}: a finding is not an object")
        severity = item.get("severity")
        subject = str(item.get("subject") or item.get("task") or "")
        text = item.get("message")
        if not text:
            parts = []
            if "baseline" in item and "candidate" in item:
                parts.append(f"{item.get('baseline')} to {item.get('candidate')}")
            if isinstance(item.get("change_pct"), (int, float)):
                parts.append(f"{item['change_pct']:+.1f}%")
            text = (subject + ": " if subject else "") + (", ".join(parts) or str(item.get("code")))
        findings.append(
            Finding(
                code=str(item.get("code") or "UNKNOWN"),
                severity=_witness_severity(severity, item.get("blocking")),
                message=_clip(text),
                subject=subject,
            )
        )
    if verdict == "PASS":
        status = OK
    elif verdict in ("INCONCLUSIVE", "INCOMPLETE"):
        status = INCONCLUSIVE
    else:
        status = OK
        if not any(f.severity == "high" for f in findings):
            findings.append(Finding(f"VERDICT_{verdict}", "high", f"{tool} reported {verdict}.", ""))
    return Evidence(
        kind="witness-result",
        path="",
        status=status,
        verdict=verdict,
        summary=str(data.get("headline") or f"{tool} reported {verdict}."),
        findings=findings,
        subject=tool,
        tool_version=str(data.get("version") or ""),
        generated_at=_when(data.get("generated_at")),
    )


# ---------------------------------------------------------------------- JUnit


def _read_junit(text: str) -> Evidence:
    what = "JUnit XML"
    upper = text[:4096].upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise EvidenceError(f"{what}: files with a DOCTYPE or ENTITY declaration are refused")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as error:
        raise EvidenceError(f"{what}: not well-formed ({error})") from None
    if root.tag not in ("testsuite", "testsuites"):
        raise EvidenceError(f"{what}: the root element is <{root.tag}>, expected <testsuite> or <testsuites>")
    findings = []
    total = failed = skipped = 0
    for case in root.iter("testcase"):
        total += 1
        name = ".".join(p for p in (case.get("classname"), case.get("name")) if p)
        bad = case.find("failure")
        code = "TEST_FAILED"
        if bad is None:
            bad = case.find("error")
            code = "TEST_ERROR"
        if bad is not None:
            failed += 1
            detail = bad.get("message") or bad.get("type") or ""
            findings.append(Finding(code, "high", _clip(f"{name}: {detail}" if detail else name), name))
        elif case.find("skipped") is not None:
            skipped += 1
    if skipped:
        findings.append(Finding("TESTS_SKIPPED", "low", f"{skipped} of {total} tests were skipped.", ""))
    stamp = root.get("timestamp")
    if stamp is None:
        first = root.find("testsuite")
        stamp = first.get("timestamp") if first is not None else None
    ran = total - skipped
    if total == 0:
        summary = "The file holds no test cases."
    elif ran == 0:
        summary = f"All {total} tests were skipped."
    else:
        summary = f"{total} tests, {failed} failed, {skipped} skipped."
    return Evidence(
        kind="junit",
        path="",
        status=OK if ran > 0 else INCONCLUSIVE,
        verdict="FAIL" if failed else ("PASS" if ran else "INCONCLUSIVE"),
        summary=summary,
        findings=findings,
        subject=str(root.get("name") or ""),
        generated_at=_when(stamp),
    )


# ------------------------------------------------------------------- registry

JsonReader = Tuple[Callable[[Any], bool], Callable[[dict], Evidence]]

# Order matters: the specific formats are tried before the generic one.
JSON_READERS: Dict[str, JsonReader] = {
    "statewitness": (_is_statewitness, _read_statewitness),
    "grantwitness": (_is_grantwitness, _read_grantwitness),
    "callwitness": (_is_callwitness, _read_callwitness),
    "incident-forensics": (_is_forensics, _read_forensics),
    "aiops-pack": (_is_aiops, _read_aiops),
    "witness-result": (_is_witness, _read_witness),
}

KINDS = tuple(JSON_READERS) + ("junit",)

LABELS = {
    "statewitness": "StateWitness",
    "grantwitness": "GrantWitness",
    "callwitness": "MCP CallWitness",
    "incident-forensics": "Agent Incident Forensics",
    "aiops-pack": "AIOps reliability pack",
    "witness-result": "witness result",
    "junit": "JUnit XML",
}


def identify(data: Any) -> Optional[str]:
    """Name the kind of a parsed JSON document, or None."""
    for kind, (matches, _) in JSON_READERS.items():
        if matches(data):
            return kind
    return None


def load_evidence(path: Any, kind: Optional[str] = None) -> Evidence:
    """Read one evidence file.

    With ``kind`` given, a file of any other kind is an error. That stops a
    passing JUnit file from standing in for a missing StateWitness result.
    """
    path = Path(path)
    try:
        size = path.stat().st_size
        if size > MAX_BYTES:
            raise EvidenceError(f"the file is {size} bytes, over the {MAX_BYTES} byte limit")
        blob = path.read_bytes()
    except OSError as error:
        raise EvidenceError(f"cannot read the file ({error.strerror or error})") from None
    if not blob.strip():
        raise EvidenceError("the file is empty")
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EvidenceError("the file is not UTF-8 text") from None

    if text.lstrip().startswith("<"):
        found = "junit"
        if kind not in (None, "junit"):
            raise EvidenceError(f"expected {LABELS[kind]}, found XML")
        evidence = _read_junit(text)
    else:
        try:
            data = json.loads(text)
        except ValueError as error:
            raise EvidenceError(f"not valid JSON ({error})") from None
        found = identify(data)
        if found is None:
            raise EvidenceError("not a format GateWitness knows (see `gatewitness formats`)")
        if kind is not None and found != kind:
            raise EvidenceError(f"expected {LABELS[kind]}, found {LABELS[found]}")
        evidence = JSON_READERS[found][1](data)

    evidence.path = str(path)
    evidence.sha256 = hashlib.sha256(blob).hexdigest()
    return evidence
