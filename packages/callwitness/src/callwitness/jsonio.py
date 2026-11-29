# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Strict JSON for catalog exports and raw tool messages."""

import json
import math
from decimal import Decimal, DecimalException


def _distinct_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON keys are ambiguous.")
        obj[key] = value
    return obj


def _decimal_number(token):
    value = float(token)
    try:
        if math.isfinite(value) and Decimal(str(value)) == Decimal(token):
            return value
    except DecimalException:
        pass
    raise ValueError("A JSON decimal exceeds the supported precision or range.")


def _integer(token):
    # A predictable ceiling also covers versions with a configurable interpreter limit.
    if len(token.lstrip("-")) <= 4300:
        try:
            return int(token)
        except ValueError:
            pass
    raise ValueError("A JSON integer exceeds the supported digit limit.")


def loads(source):
    """Reject ambiguous objects and numbers whose stored representation would differ."""
    return json.loads(source, object_pairs_hook=_distinct_keys, parse_constant=_decimal_number,
                      parse_float=_decimal_number, parse_int=_integer)
