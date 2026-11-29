# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Export a native Pydantic AI message history as an ordinary pytest regression."""
import json
import keyword
import math
from importlib import resources
from pathlib import Path


MAX_HISTORY_BYTES = 16 * 1024 * 1024
MAX_RESPONSES = 256
REQUEST_PARTS = {"system-prompt", "user-prompt", "tool-return", "retry-prompt", "retry-feedback"}
LEGACY_REQUESTS = {"system", "user", "tool-return", "retry-prompt"}


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in JSON")
        result[key] = value
    return result


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Non-finite number in JSON")
    return number


def _read_json(data):
    try:
        return json.loads(data, object_pairs_hook=_unique_keys, parse_float=_finite_float,
                          parse_constant=_finite_float)
    except RecursionError as exc:
        raise ValueError("JSON nesting exceeds the supported depth") from exc


def _entrypoint(value):
    if not isinstance(value, str) or value.count(":") != 1:
        raise ValueError("Use an importable module:function entry point")
    module, function = value.split(":")
    for identifier in [*module.split("."), function]:
        if not identifier.isidentifier() or keyword.iskeyword(identifier):
            raise ValueError("Use an importable module:function entry point")
    return value


def _text(value, field, *, nonempty=False):
    if not isinstance(value, str) or (nonempty and not value):
        raise ValueError(f"{field} must be a{' non-empty' if nonempty else ''} string")
    return value


def _parts(message, key, where):
    parts = message.get(key)
    if not isinstance(parts, list) or not parts or not all(isinstance(part, dict) for part in parts):
        raise ValueError(f"{where}.{key} must be a non-empty array of objects")
    return parts


def _validate_call(part, where, *, legacy):
    _text(part.get("tool_name"), f"{where}.tool_name", nonempty=True)
    _text(part.get("tool_call_id"), f"{where}.tool_call_id", nonempty=True)
    if "args" not in part:
        raise ValueError(f"{where}.args is missing")
    args = part["args"]
    if legacy:
        valid = isinstance(args, dict) and (
            (set(args) == {"args_json"} and isinstance(args["args_json"], str))
            or (set(args) == {"args_dict"} and isinstance(args["args_dict"], dict))
        )
    else:
        # None is a native representation of a no-argument call. A malformed
        # argument string can be the very input that triggered the incident.
        valid = args is None or isinstance(args, (str, dict))
    if not valid:
        raise ValueError(f"{where}.args has an unsupported tool argument format")


def _validate_response(message, where, legacy):
    if legacy:
        if message["role"] == "model-text-response":
            _text(message.get("content"), f"{where}.content")
        else:
            for index, call in enumerate(_parts(message, "calls", where)):
                _validate_call(call, f"{where}.calls[{index}]", legacy=True)
        return
    if message.get("failed_attempts"):
        raise ValueError(f"{where}: fallback attempts cannot be replayed from recorded model replies")
    if message.get("finish_reason") not in (None, "stop", "tool_call"):
        raise ValueError(f"{where}: response finish_reason requires unsupported provider behavior")
    for index, part in enumerate(_parts(message, "parts", where)):
        field = f"{where}.parts[{index}]"
        kind = part.get("part_kind")
        if kind == "text":
            _text(part.get("content"), f"{field}.content")
        elif kind == "tool-call":
            _validate_call(part, field, legacy=False)
        else:
            raise ValueError(f"{field}: only text and tool-call response parts support replay")


def _request_parts(message, where, legacy):
    if legacy:
        kind = {"user": "user-prompt", "system": "system-prompt"}.get(message["role"], message["role"])
        yield kind, message, where
    else:
        for index, part in enumerate(_parts(message, "parts", where)):
            kind = part.get("part_kind")
            field = f"{where}.parts[{index}]"
            if not isinstance(kind, str) or kind not in REQUEST_PARTS:
                raise ValueError(f"{field}: unsupported request part_kind")
            yield kind, part, field


def _extract(history):
    if not isinstance(history, list) or not history or not isinstance(history[0], dict):
        raise ValueError("Expected a native Pydantic AI message history array with one run")
    legacy = "role" in history[0]
    previous = None
    prompt = None
    run_ids = set()
    responses = []
    for index, message in enumerate(history):
        where = f"history[{index}]"
        if not isinstance(message, dict):
            raise ValueError(f"{where} must be a native message object")
        if message.get("state") not in (None, "complete"):
            raise ValueError(f"{where}: incomplete or interrupted message content is unsupported")
        run_id = message.get("run_id")
        if run_id is not None:
            run_ids.add(_text(run_id, f"{where}.run_id", nonempty=True))
            if len(run_ids) != 1:
                raise ValueError(f"{where}: multiple run IDs; export one run")
        if legacy:
            role = message.get("role")
            if not isinstance(role, str) or "kind" in message:
                raise ValueError(f"{where}: expected a legacy role-discriminated message")
            if role in LEGACY_REQUESTS:
                kind = "request"
            elif role in ("model-structured-response", "model-text-response"):
                kind = "response"
            else:
                raise ValueError(f"{where}: unsupported legacy message role")
        else:
            kind = message.get("kind")
            if kind not in ("request", "response") or "role" in message:
                raise ValueError(f"{where}: expected kind=request or kind=response")
        if kind == "response":
            if previous != "request" or prompt is None:
                raise ValueError(f"{where}: each model response needs a preceding request and user prompt")
            _validate_response(message, where, legacy)
            responses.append(message)
            if len(responses) > MAX_RESPONSES:
                raise ValueError(f"History exceeds {MAX_RESPONSES} recorded model responses")
        else:
            if previous == "request" and not legacy:
                raise ValueError(f"{where}: consecutive model requests cannot identify the recorded reply")
            for part_kind, part, field in _request_parts(message, where, legacy):
                if part_kind == "user-prompt":
                    if prompt is not None or responses:
                        raise ValueError(f"{field}: export one run with one text user prompt")
                    prompt = _text(part.get("content"), f"{field}.content")
                elif part_kind == "system-prompt":
                    if responses:
                        raise ValueError(f"{field}: mid-run system messages are unsupported")
                    _text(part.get("content"), f"{field}.content")
                elif not responses or "content" not in part:
                    raise ValueError(f"{field}: tool or retry feedback needs a preceding model response and content")
        previous = kind
    if prompt is None or not responses:
        raise ValueError("Replay needs one text user prompt and at least one recorded model response")
    return {"format": "pydantic-ai-legacy" if legacy else "pydantic-ai",
            "prompt": prompt, "responses": responses}, previous == "request"


def export_regression(history: Path, *, target: str, out: Path, assertion: str | None = None,
                      expected_json: str | None = None, allow_request_boundary: bool = False) -> Path:
    """Validate the capture and emit a fixture and a standalone, editable pytest module.

    Callable names come from the operator; generating a test never imports them.
    The response fixture carries original model content and must be reviewed before sharing.
    """
    from .cli import output_directory

    target = _entrypoint(target)
    if (assertion is None) == (expected_json is None):
        raise ValueError("Supply exactly one of --assertion or --expect-json")
    if assertion is not None:
        assertion = _entrypoint(assertion)
    if allow_request_boundary and assertion is None:
        raise ValueError("--allow-request-boundary requires an explicit --assertion")
    with Path(history).open("rb") as source:
        data = source.read(MAX_HISTORY_BYTES + 1)
    if len(data) > MAX_HISTORY_BYTES:
        raise ValueError("History exceeds 16 MiB")
    fixture, trailing_request = _extract(_read_json(data.decode("utf-8-sig")))
    if allow_request_boundary and not trailing_request:
        raise ValueError("--allow-request-boundary requires a history ending with a request")
    if expected_json is not None:
        fixture["expected_output"] = _read_json(expected_json)
    try:
        payload = json.dumps(fixture, indent=2, ensure_ascii=True, allow_nan=False)
    except RecursionError as exc:
        raise ValueError("Fixture nesting exceeds the supported depth") from exc
    template = resources.files(__package__).joinpath("regression_pytest.py").read_text(encoding="utf-8")
    module = template.replace('TARGET = "example:run_case"', f"TARGET = {target!r}")
    module = module.replace("ASSERTION = None", f"ASSERTION = {assertion!r}")
    module = module.replace("ALLOW_REQUEST_BOUNDARY = False", f"ALLOW_REQUEST_BOUNDARY = {bool(allow_request_boundary)}")
    out = Path(out)
    with output_directory(out) as stage:
        (stage / "__init__.py").write_text("", encoding="utf-8")
        (stage / "replay.json").write_text(payload + "\n", encoding="utf-8", newline="\n")
        (stage / "test_regression.py").write_text(module, encoding="utf-8", newline="\n")
    return out
