# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""User-owned configuration must reject ambiguity instead of weakening budgets."""

import hashlib
from decimal import Decimal

import pytest

from agentcostwitness import config
from agentcostwitness.model import InputError


PRICE_YAML = """schema_version: '1.0'
as_of: 2026-11-17
currency: USD
models:
  example/small:
    input_per_million: 0.123456789012345678
    output_per_million: '6'
    cache_read_per_million: 0
    cache_write_per_million: 2.5
"""
POLICY_YAML = """schema_version: '1.0'
minimum_samples: 3
allow_single_sample: false
unmatched_tasks: inconclusive
limits:
  cost:
    max_increase_pct: 15
  model_calls:
    max: 40
"""


def put(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    return path


def test_prices_keep_decimal_precision_date_and_source_fingerprint(tmp_path):
    path = put(tmp_path, PRICE_YAML)
    book = config.load_prices(path)
    assert book.as_of == "2026-11-17"
    assert book.currency == "USD"
    assert book.missing_cache == "unknown"
    assert book.models["example/small"]["input_per_million"] == Decimal("0.123456789012345678")
    assert book.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert book.metadata()["sha256"] == book.sha256


def test_default_policy_and_absent_price_file():
    assert config.load_prices(None) is None
    policy = config.load_policy(None)
    assert policy.required_samples == 3
    assert policy.limits == {"cost": {"max_increase_pct": Decimal(15)}, "model_calls": {"max": Decimal(40)}}


def test_policy_single_sample_override_is_explicit_and_reported(tmp_path):
    policy = config.load_policy(put(tmp_path, POLICY_YAML.replace("allow_single_sample: false", "allow_single_sample: true")))
    assert policy.minimum_samples == 3
    assert policy.required_samples == 1
    assert policy.as_dict()["allow_single_sample"] is True
    assert policy.as_dict()["effective_minimum_samples"] == 1


@pytest.mark.parametrize("value", ["-1", ".nan", ".inf", "-.inf", "NaN", "Infinity", "true", "[]", "{}", "1e999"])
def test_bad_price_values_never_become_real_prices(tmp_path, value):
    text = PRICE_YAML.replace("input_per_million: 0.123456789012345678", "input_per_million: " + value)
    with pytest.raises(InputError):
        config.load_prices(put(tmp_path, text))


@pytest.mark.parametrize("value", ["-1", ".nan", ".inf", "true", "[]", "{}", "1e999"])
def test_bad_budget_values_never_disable_a_limit(tmp_path, value):
    with pytest.raises(InputError):
        config.load_policy(put(tmp_path, POLICY_YAML.replace("max: 40", "max: " + value)))


@pytest.mark.parametrize("old,new,loader,text", [
    ("currency: USD", "curreny: USD", config.load_prices, PRICE_YAML),
    ("input_per_million:", "input_per_milion:", config.load_prices, PRICE_YAML),
    ("minimum_samples:", "min_samples:", config.load_policy, POLICY_YAML),
    ("model_calls:", "model_call:", config.load_policy, POLICY_YAML),
    ("max_increase_pct:", "max_increase_percent:", config.load_policy, POLICY_YAML),
])
def test_configuration_typos_are_usage_errors(tmp_path, old, new, loader, text):
    with pytest.raises(InputError):
        loader(put(tmp_path, text.replace(old, new)))


@pytest.mark.parametrize("text,loader", [
    (PRICE_YAML + "currency: EUR\n", config.load_prices),
    (PRICE_YAML.replace("    output_per_million:", "    input_per_million: 1\n    output_per_million:"), config.load_prices),
    (POLICY_YAML.replace("    max: 40", "    max: 40\n    max: 400"), config.load_policy),
])
def test_duplicate_yaml_keys_cannot_silently_override_settings(tmp_path, text, loader):
    with pytest.raises(InputError, match="unique"):
        loader(put(tmp_path, text))


@pytest.mark.parametrize("suffix", [
    "description: &private_anchor text\n", "description: *private_anchor\n",
    "description: !!python/object:private_payload {}\n",
])
def test_aliases_anchors_and_unsafe_tags_are_rejected_without_payload_echo(tmp_path, suffix):
    with pytest.raises(InputError) as caught:
        config.load_prices(put(tmp_path, PRICE_YAML + suffix))
    assert "private_anchor" not in str(caught.value)
    assert "private_payload" not in str(caught.value)


@pytest.mark.parametrize("old,new", [
    ("schema_version: '1.0'", "schema_version: 1.0"),
    ("as_of: 2026-11-17", "as_of: '2026-02-30'"),
    ("as_of: 2026-11-17", "as_of: 'yesterday'"),
    ("currency: USD", "currency: usd"),
    ("currency: USD", "currency: US"),
    ("  example/small:", "  '':"),
    ("  example/small:", "  123:"),
])
def test_invalid_price_identity_or_metadata_fails(tmp_path, old, new):
    with pytest.raises(InputError):
        config.load_prices(put(tmp_path, PRICE_YAML.replace(old, new)))


@pytest.mark.parametrize("old,new", [
    ("minimum_samples: 3", "minimum_samples: 1"),
    ("minimum_samples: 3", "minimum_samples: true"),
    ("minimum_samples: 3", "minimum_samples: 3.5"),
    ("allow_single_sample: false", "allow_single_sample: 'false'"),
    ("unmatched_tasks: inconclusive", "unmatched_tasks: pass"),
    ("limits:\n  cost:\n    max_increase_pct: 15\n  model_calls:\n    max: 40", "limits: {}"),
])
def test_invalid_policy_cannot_relax_a_gate_accidentally(tmp_path, old, new):
    with pytest.raises(InputError):
        config.load_policy(put(tmp_path, POLICY_YAML.replace(old, new)))


def test_zero_prices_and_limits_are_valid(tmp_path):
    book = config.load_prices(put(tmp_path, PRICE_YAML.replace("0.123456789012345678", "0")))
    assert book.models["example/small"]["input_per_million"] == 0
    policy = config.load_policy(put(tmp_path, POLICY_YAML.replace("max: 40", "max: 0")))
    assert policy.limits["model_calls"]["max"] == 0


@pytest.mark.parametrize("value", ["'1e-400'", "'1e-13'", "0.1234567890123456789"])
def test_unsupported_decimal_precision_is_rejected_before_json_can_round_money_to_zero(tmp_path, value):
    text = PRICE_YAML.replace("input_per_million: 0.123456789012345678", "input_per_million: " + value)
    with pytest.raises(InputError):
        config.load_prices(put(tmp_path, text))


def test_smallest_supported_positive_rate_remains_positive(tmp_path):
    book = config.load_prices(put(tmp_path, PRICE_YAML.replace("0.123456789012345678", "'1e-12'")))
    assert book.models["example/small"]["input_per_million"] == Decimal("1e-12")


def test_exact_provider_price_wins_over_explicit_model_fallback(tmp_path):
    text = PRICE_YAML + "  small:\n    input_per_million: 99\n    output_per_million: 99\n"
    book = config.load_prices(put(tmp_path, text))
    assert book.lookup("example", "small")["output_per_million"] == 6
    assert book.lookup("another", "small")["output_per_million"] == 99
    assert book.lookup("example", "missing") is None
    assert book.lookup("example", None) is None


@pytest.mark.parametrize("raw", [b"", b"\xff", b"[not a mapping]", b"schema_version: [", b"[" * 2000 + b"]" * 2000])
def test_malformed_configuration_errors_are_safe(tmp_path, raw):
    with pytest.raises(InputError) as caught:
        config.load_policy(put(tmp_path, raw))
    assert str(tmp_path) not in str(caught.value)


def test_missing_configuration_diagnostic_never_discloses_path(tmp_path):
    secret = "private-path-marker.yaml"
    with pytest.raises(InputError) as caught:
        config.load_prices(tmp_path / secret)
    assert secret not in str(caught.value)


def test_configuration_size_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "MAX_CONFIG_BYTES", 5)
    with pytest.raises(InputError, match="limit"):
        config.load_prices(put(tmp_path, PRICE_YAML))
