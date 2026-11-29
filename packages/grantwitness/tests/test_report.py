# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json

import pytest

from grantwitness import audit
from grantwitness.policy import build_policy
from grantwitness.report import FORMATS, SECTIONS, to_html, to_json, to_markdown, to_text

from conftest import call, catalog, tool


@pytest.fixture
def full(shop_catalog):
    policy = build_policy(
        {
            "agent": "refund-agent",
            "grant": ["get_order", "delete_customer", "issue_credit"],
            "limits": {"refund_order": {"amount_cents": {"max": 100}}},
        }
    )
    calls = [call("get_order", line=i) for i in range(1, 21)]
    calls += [call("refund_order", line=40, ok=False, amount_cents=500), call("made_up", line=41)]
    return audit(shop_catalog, calls, policy, catalog_source="the call logs")


@pytest.fixture
def clean():
    return audit(catalog(tool("a", readOnlyHint=True)), [call("a", line=i) for i in range(1, 21)])


def test_every_code_has_a_section():
    from grantwitness.audit import CODES

    assert sorted(code for _, codes in SECTIONS for code in codes) == sorted(CODES)


def test_text_has_every_finding_and_the_tool_table(full):
    text = to_text(full)
    for f in full.findings:
        assert f"{f.code}  {f.tool}" in text and f.message in text
    assert "result   FAIL  4 high, 1 medium, 1 low" in text
    assert "holds    2 tool(s), server offers 4 (allowlist from the policy file)" in text
    assert "used     3 tool(s) in 22 call(s) across 1 log(s), 1 failed" in text
    assert "(does not fail the gate)" in text
    assert "refund_order     write        1 (1 failed)  called, not granted" in text
    assert "\x1b[" not in text


def test_text_color_only_when_asked(full):
    assert "\x1b[1;31mFAIL\x1b[0m" in to_text(full, color=True)


def test_text_for_a_clean_run(clean):
    text = to_text(clean)
    assert "result   PASS  0 high, 0 medium, 0 low" in text
    assert "no allowlist, so every offered tool counts" in text
    assert "never used" not in text


def test_json_round_trips(full):
    data = json.loads(to_json(full))
    assert data["verdict"] == "FAIL" and data["agent"] == "refund-agent"
    assert [f["code"] for f in data["findings"]] == [f.code for f in full.findings]
    assert data["summary"]["calls"] == 22 and len(data["tools"]) == 5


def test_markdown_tables(full):
    md = to_markdown(full)
    assert md.startswith("## GrantWitness: refund-agent\n\n**FAIL** (4 high, 1 medium, 1 low).")
    assert "### Used and never granted (2)" in md and "| high | `UNLISTED_CALL` | `made_up` |" in md
    assert "### Every tool" in md and "| `get_order` | read-only | 20 | used |" in md


def test_markdown_escapes_pipes():
    report = audit(catalog(tool("a|b", destructiveHint=True), tool("ok")), [call("ok", line=i) for i in range(20)])
    assert "`a\\|b`" in to_markdown(report)


def test_html_is_self_contained_and_complete(full):
    page = to_html(full)
    assert page.startswith("<!doctype html>") and page.rstrip().endswith("</html>")
    assert "<title>GrantWitness: FAIL - refund-agent</title>" in page
    for needle in ("http://", "https://", "<script", "<link", "<img"):
        assert needle not in page
    for f in full.findings:
        assert f.code in page
    assert "<code>refund_order</code> was called 1 time" in page
    assert "tool list: the call logs" in page and "prefers-color-scheme:dark" in page


def test_html_escapes_hostile_names():
    evil = "<script>alert(1)</script>"
    report = audit(
        catalog(tool(evil, destructiveHint=True), tool("ok")),
        [call("ok", line=i) for i in range(20)] + [call("<img src=x>")],
        agent="<b>agent</b>",
    )
    page = to_html(report)
    assert "<script>" not in page and "<img" not in page and "<b>agent</b>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page


def test_reports_never_carry_argument_values_outside_limit_findings(shop_catalog):
    calls = [call("get_order", line=i, token="s3cr3t-token") for i in range(1, 21)]
    report = audit(shop_catalog, calls)
    for render in (to_text, to_json, to_markdown, to_html):
        assert "s3cr3t" not in render(report)


def test_redacted_report_in_every_format(shop_catalog):
    policy = build_policy({"limits": {"get_order": {"token": {"max_length": 3}}}})
    calls = [call("get_order", line=i, token="s3cr3t-token") for i in range(1, 21)]
    plain = audit(shop_catalog, calls, policy)
    hidden = audit(shop_catalog, calls, policy, redact=True)
    for render in (to_text, to_json, to_markdown, to_html):
        assert "s3cr3t" in render(plain)
        assert "s3cr3t" not in render(hidden) and "str, 12 chars" in render(hidden)


def test_inconclusive_report_in_every_format(shop_catalog):
    report = audit(shop_catalog, [])
    assert "INCONCLUSIVE" in to_text(report) and "t-warn'>INCONCLUSIVE" in to_html(report)
    assert json.loads(to_json(report))["exit_code"] == 2 and "**INCONCLUSIVE**" in to_markdown(report)


def test_warnings_show_everywhere(shop_catalog):
    report = audit(shop_catalog, [call("get_order")])
    for render in (to_text, to_markdown, to_html):
        assert "Only 1 call in 1 log" in render(report)


def test_formats_table():
    assert set(FORMATS) == {"json", "md", "html"}
