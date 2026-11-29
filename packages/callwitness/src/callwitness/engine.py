# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Compare observed MCP arguments against two offline input contracts."""

import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import unquote

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable


class InputError(ValueError):
    """An input cannot be evaluated within the supported contract."""


_DIALECT = "https://json-schema.org/draft/2020-12/schema"
_SCHEMA_MAPS = {"$defs", "properties", "patternProperties", "dependentSchemas"}
_SCHEMA_LISTS = {"allOf", "anyOf", "oneOf", "prefixItems"}
_SCHEMA_SINGLE = {
    "additionalProperties", "contains", "else", "if", "items", "not", "propertyNames",
    "then", "unevaluatedItems", "unevaluatedProperties", "contentSchema",
}
_ANNOTATIONS = {
    "$anchor", "$comment", "$id", "$schema", "contentEncoding", "contentMediaType",
    "default", "deprecated", "description", "examples", "readOnly", "title", "writeOnly",
}
_KEYWORDS = (
    (set(Draft202012Validator.VALIDATORS) - {"$dynamicRef"})
    | _SCHEMA_MAPS | _SCHEMA_LISTS | _SCHEMA_SINGLE | _ANNOTATIONS
)
_MESSAGES = {
    "required": "A required property is missing.",
    "type": "The value does not match the required type.",
    "enum": "The value is outside the allowed choices.",
    "const": "The value differs from the required constant.",
    "additionalProperties": "The object contains a disallowed property.",
    "unevaluatedProperties": "The object contains a disallowed property.",
    "pattern": "The string does not match the required pattern.",
    "missing_tool": "The catalog does not list this tool.",
    "false_schema": "The schema rejects this input.",
}
_STATUSES = ("regression", "retained", "baseline_invalid", "recovered")


def _pointer(parts):
    return "".join("/" + str(key).replace("~", "~0").replace("/", "~1") for key in parts)


def _exact_numbers(value):
    # Binary floats can make valid decimal multiples fail JSON Schema validation.
    if isinstance(value, float):
        if not math.isfinite(value):
            raise InputError("Input numbers must be finite.")
        number = Decimal(str(value))
        return int(number) if value.is_integer() else number
    if isinstance(value, dict):
        return {key: _exact_numbers(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_exact_numbers(child) for child in value]
    return value


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _subschemas(node):
    for key in _SCHEMA_MAPS.intersection(node):
        for name, child in node[key].items():
            yield (key, name), child
    for key in _SCHEMA_LISTS.intersection(node):
        for index, child in enumerate(node[key]):
            yield (key, index), child
    for key in _SCHEMA_SINGLE.intersection(node):
        yield (key,), node[key]


@dataclass
class _Contract:
    signature: str
    validator: Draft202012Validator
    field_names: set


def _compile(schema, where):
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise InputError(f"{where} must declare an object inputSchema.")
    try:
        Draft202012Validator.check_schema(schema)
        signature = json.dumps(schema, sort_keys=True, ensure_ascii=True, allow_nan=False)
    except (SchemaError, ValueError, TypeError, RecursionError):
        raise InputError(f"{where} has an invalid Draft 2020-12 inputSchema.") from None

    normalized = _exact_numbers(schema)
    pointers, anchors, refs, fields = set(), set(), set(), set()
    pending = [((), normalized)]
    while pending:
        path, node = pending.pop()
        pointers.add(_pointer(path))
        if isinstance(node, bool):
            continue
        if set(node) - _KEYWORDS:
            raise InputError(f"{where} contains an unsupported schema keyword.")
        if node.get("$schema", _DIALECT) not in {_DIALECT, _DIALECT + "#"}:
            raise InputError(f"{where} uses an unsupported JSON Schema dialect.")
        if path and "$id" in node:
            raise InputError(f"{where} contains an unsupported nested schema resource.")
        if "$ref" in node:
            ref = node["$ref"]
            if not ref.startswith("#"):
                raise InputError(f"{where} contains a non-local schema reference.")
            refs.add(unquote(ref[1:]))
        if "$anchor" in node:
            anchor = node["$anchor"]
            if anchor in anchors:
                raise InputError(f"{where} contains a duplicate schema anchor.")
            anchors.add(anchor)
        fields.update(node.get("properties", {}))
        fields.update(node.get("required", []))
        try:
            for pattern in node.get("patternProperties", {}):
                re.compile(pattern)
            if "pattern" in node:
                re.compile(node["pattern"])
        except (re.error, OverflowError):
            raise InputError(f"{where} contains an unsupported regular expression.") from None
        for suffix, sub in _subschemas(node):
            # jsonschema drops the final instance path on direct false schemas.
            # Its equivalent object form preserves field names and array indexes.
            original = sub
            if sub is False and suffix[0] in {"properties", "patternProperties", "prefixItems", "items", "$defs"}:
                sub = {"not": {}}
                if len(suffix) == 2:
                    node[suffix[0]][suffix[1]] = sub
                else:
                    node[suffix[0]] = sub
            pending.append((path + suffix, original))

    if refs - pointers - anchors:
        raise InputError(f"{where} contains a reference to a missing or non-schema location.")

    # An explicit empty registry disables remote retrieval in referencing.
    validator = Draft202012Validator(normalized, registry=Registry())
    return _Contract(signature, validator, fields)


def _catalog(data, label):
    if not isinstance(data, dict):
        raise InputError(f"{label} must be a tools/list object.")
    if "result" in data:
        if data.get("jsonrpc") != "2.0" or "error" in data or "id" not in data:
            raise InputError(f"{label} must be a successful JSON-RPC result.")
        data = data["result"]
    if not isinstance(data, dict) or not isinstance(data.get("tools"), list):
        raise InputError(f"{label} must contain a tools array.")
    if data.get("nextCursor") is not None:
        raise InputError(f"{label} is paginated. Combine every page before comparison.")
    result = {}
    for index, tool in enumerate(data["tools"]):
        where = f"{label} tool {index + 1}"
        if not isinstance(tool, dict) or not _text(tool.get("name")):
            raise InputError(f"{where} needs a nonempty name.")
        if tool["name"] in result:
            raise InputError(f"{label} contains a duplicate tool name.")
        result[tool["name"]] = _compile(tool.get("inputSchema"), where)
    return result


def _calls(corpus):
    if (not isinstance(corpus, dict) or type(corpus.get("version")) is not int
            or corpus["version"] != 1):
        raise InputError("The call corpus must declare integer version 1.")
    calls = corpus.get("calls")
    if not isinstance(calls, list) or not calls:
        raise InputError("The call corpus must contain a nonempty calls array.")
    seen = set()
    for index, call in enumerate(calls):
        if not isinstance(call, dict) or not all(_text(call.get(k)) for k in ("id", "workflow", "tool")):
            raise InputError(f"Call {index + 1} must identify its id, workflow and tool.")
        if not isinstance(call.get("arguments"), dict):
            raise InputError(f"Call {index + 1} must contain an arguments object.")
        if call["id"] in seen:
            raise InputError("Call ids must be unique.")
        seen.add(call["id"])
    return calls


def _safe_path(path, field_names):
    # Dynamic object keys may themselves contain customer data. Report their parent.
    parts = []
    for key in path:
        if isinstance(key, str) and key not in field_names:
            break
        parts.append(key)
    return _pointer(parts)


def _issues(contract, arguments):
    if contract is None:
        return [{"path": "", "keyword": "missing_tool", "message": _MESSAGES["missing_tool"]}]
    issues = set()
    try:
        for error in contract.validator.iter_errors(arguments):
            keyword = error.validator or "false_schema"
            path = tuple(error.absolute_path)
            if keyword == "required":
                for name in error.validator_value:
                    if name not in error.instance:
                        issues.add((_safe_path(path + (name,), contract.field_names), keyword))
            else:
                issues.add((_safe_path(path, contract.field_names), keyword))
    except (Unresolvable, RecursionError, ArithmeticError, re.error):
        raise InputError("Schema evaluation failed. Check references, recursion and numeric bounds.") from None
    return [
        {"path": path, "keyword": keyword, "message": _MESSAGES.get(keyword, "Input violates this constraint.")}
        for path, keyword in sorted(issues)
    ]


def analyze(baseline: dict, candidate: dict, corpus: dict) -> dict:
    """Evaluate only the supplied calls, preserving their input order."""
    old, new = _catalog(baseline, "Baseline"), _catalog(candidate, "Candidate")
    calls = _calls(corpus)
    counts = dict.fromkeys(_STATUSES, 0)
    observed, results = set(), []
    for call in calls:
        name = call["tool"]
        observed.add(name)
        arguments = _exact_numbers(call["arguments"])
        before, after = _issues(old.get(name), arguments), _issues(new.get(name), arguments)
        if before:
            status = "baseline_invalid" if after else "recovered"
        else:
            status = "regression" if after else "retained"
        counts[status] += 1
        results.append({
            "id": call["id"], "workflow": call["workflow"], "tool": name,
            "status": status, "before": before, "after": after,
        })
    return {
        "version": 1, "summary": {"total": len(calls), **counts}, "calls": results,
        "coverage": {
            "baseline_tools": sorted(old), "candidate_tools": sorted(new),
            "observed_tools": sorted(observed), "unobserved_candidate_tools": sorted(new.keys() - observed),
        },
        "catalog": {
            "added": sorted(new.keys() - old.keys()), "removed": sorted(old.keys() - new.keys()),
            "changed_input": sorted(k for k in old.keys() & new if old[k].signature != new[k].signature),
        },
    }
