# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
import json
import sqlite3
import xml.etree.ElementTree as ET

import pytest

import statewitness
from conftest import BEFORE, REFUND_1, after_refund, judged, spec_of
from statewitness import Snapshot, Verdict
from statewitness.evidence import ToolCall
from statewitness.learn import suggest, to_yaml
from statewitness.report import FORMATS, to_html, to_junit, to_markdown, to_text
from statewitness.verdict import unverifiable

SPEC = {
    "name": "refund-1",
    "state": {"db": {"sqlite": "shop.db"}},
    "expect": [
        {"changed": "db/orders/1/status", "to": "refunded"},
        {"added": "db/refunds/*", "where": {"order_id": 1}},
    ],
}


def refund(shop, order=1):
    con = sqlite3.connect(shop / "shop.db")
    con.execute("UPDATE orders SET status='refunded' WHERE id=?", (order,))
    con.execute("INSERT INTO refunds (order_id, amount) VALUES (?, 50)", (order,))
    con.commit()
    con.close()


# --- Python API ---------------------------------------------------------------


def test_watch_verifies_a_block_that_did_the_work(shop):
    with statewitness.watch(SPEC, root=shop) as run:
        refund(shop)
        run.claim(success=True)
    assert run.result.verified
    assert run.result.claim_detail == "agent reported success"
    run.result.assert_verified()


def test_watch_without_a_claim_treats_a_clean_exit_as_success(shop):
    with statewitness.watch(SPEC, root=shop) as run:
        pass
    assert run.result.verdict is Verdict.FALSE_SUCCESS
    with pytest.raises(AssertionError, match="a required change is missing"):
        run.result.assert_verified()


def test_watch_takes_the_agents_own_failure_report(shop):
    with statewitness.watch(SPEC, root=shop) as run:
        refund(shop)
        run.claim(success=False, detail="agent replied: I could not do that")
    assert run.result.verdict is Verdict.FALSE_FAILURE
    assert "I could not do that" in run.result.summary()


def test_watch_counts_an_exception_as_failure_and_lets_it_through(shop):
    with pytest.raises(RuntimeError, match="agent crashed"):
        with statewitness.watch(SPEC, root=shop) as run:
            refund(shop, order=2)
            raise RuntimeError("agent crashed")
    assert run.result.verdict is Verdict.DIRTY_FAILURE
    assert "raised RuntimeError: agent crashed" in run.result.claim_detail


def test_watch_accepts_a_spec_file_and_a_spec_object(shop):
    with statewitness.watch(shop / "spec.yaml") as run:
        refund(shop)
    assert run.result.verified
    spec = statewitness.load_spec(shop / "spec.yaml")
    with statewitness.watch(spec) as again:
        pass
    assert again.result.verdict is Verdict.FALSE_SUCCESS


def test_watch_is_unverifiable_when_the_first_snapshot_fails(shop):
    (shop / "shop.db").write_bytes(b"garbage" * 200)
    with statewitness.watch(SPEC, root=shop) as run:
        pass
    assert run.result.verdict is Verdict.UNVERIFIABLE and "before snapshot failed" in run.result.error


def test_watch_reads_a_call_log(shop):
    spec = {**SPEC, "evidence": {"mcp_calls": "calls.jsonl"}}
    spec["expect"] = [{**SPEC["expect"][0], "via": "refund"}]
    (shop / "calls.jsonl").write_text('{"tool": "stale"}\n', encoding="utf-8")
    with statewitness.watch(spec, root=shop) as run:
        assert not (shop / "calls.jsonl").exists()
        (shop / "calls.jsonl").write_text('{"tool": "refund", "ok": false, "error": "down"}\n', encoding="utf-8")
    assert run.result.checks[0].cause_code == "tool_error_ignored"


def test_public_names_are_importable():
    for name in statewitness.__all__:
        assert hasattr(statewitness, name)


# --- learn --------------------------------------------------------------------


def snaps(before, after, pk=None):
    meta = {"db": {"kind": "sqlite", "pk": pk or {"orders": ["id"], "refunds": ["id"]}}}
    return Snapshot(state=before, meta=meta), Snapshot(state=after, meta=meta)


def test_learn_drops_generated_keys_and_merges_equal_rows():
    after = after_refund(1)
    after["db"]["refunds"]["2"] = {"id": 2, "order_id": 1, "amount": 50}
    after["db"]["refunds"]["3"] = {"id": 3, "order_id": 9, "amount": 50}
    assert suggest(spec_of(), *snaps(BEFORE, after)) == [
        {"changed": "db/orders/1/status", "from": "paid", "to": "refunded"},
        {"added": "db/refunds/*", "where": {"order_id": 1, "amount": 50}, "count": 2},
        {"added": "db/refunds/*", "where": {"order_id": 9, "amount": 50}},
    ]


def test_learn_skips_allowed_changes_and_handles_removals():
    after = {"db": {"orders": {"1": BEFORE["db"]["orders"]["1"]}, "refunds": {"1": {"id": 1, "order_id": 1}}}}
    items = suggest(spec_of(allow=["db/refunds/**"]), *snaps(BEFORE, after))
    assert items == [{"removed": "db/orders/*", "where": {"status": "paid"}}]


def test_learn_leaves_out_timestamps_and_random_ids():
    before = {"db": {"orders": {"1": {"id": 1, "status": "paid", "updated_at": "2026-01-01T00:00:00+00:00"}},
                     "refunds": {}}}
    after = {"db": {"orders": {"1": {"id": 1, "status": "paid", "updated_at": "2026-02-02 10:30:00"}},
                    "refunds": {"1": {"id": 1, "order_id": 1, "created_at": "2026-02-02T10:30:00.123Z",
                                      "trace": "0b1f6c1e-8d2a-4c57-9a61-3f1f8f0e2a77", "note": "2026 was fine"}}}}
    left_out: set = set()
    items = suggest(spec_of(), *snaps(before, after), left_out)
    assert items == [
        {"changed": "db/orders/1/updated_at"},
        {"added": "db/refunds/*", "where": {"order_id": 1, "note": "2026 was fine"}},
    ]
    assert left_out == {"updated_at", "created_at", "trace"}


def test_learn_names_a_whole_new_resource():
    after = {**BEFORE, "files": {"a.json": {"k": 1}}}
    assert {"added": "files"} in suggest(spec_of(), Snapshot(state=BEFORE), Snapshot(state=after))


def test_learned_yaml_loads_as_a_valid_spec_fragment():
    import yaml

    text = to_yaml(suggest(spec_of(), *snaps(BEFORE, after_refund(1))))
    data = yaml.safe_load(text)
    statewitness.build_spec({"state": {"db": {"sqlite": "x.db"}}, **data})
    assert yaml.safe_load(to_yaml([])) == {"expect": []}


# --- reports ------------------------------------------------------------------

CALLS = [ToolCall("refund", {"order": 1}, ok=False, error="gateway <down> | 503", duration_ms=12.5)]


def results():
    return {
        "verified": judged(REFUND_1, BEFORE, after_refund(1), calls=[ToolCall("refund", {"order": 1})]),
        "false_success": judged(REFUND_1 + [{**REFUND_1[1], "via": "refund"}], BEFORE, BEFORE, calls=CALLS),
        "side_effects": judged(REFUND_1, BEFORE, after_refund(1, 2)),
        "honest_failure": judged(REFUND_1, BEFORE, BEFORE, claimed=False),
        "unverifiable": unverifiable("s", "before snapshot failed: <boom>"),
    }


@pytest.mark.parametrize("name", list(FORMATS) + ["text"])
def test_every_format_renders_every_verdict(name):
    render = FORMATS.get(name, to_text)
    for result in results().values():
        text = render(result)
        assert result.verdict.value in text


def test_text_says_a_repeated_cause_once():
    text = to_text(results()["false_success"])
    assert text.count("returned an error (gateway <down> | 503)") == 1
    assert text.count("same cause as above [tool_error_ignored]") == 1
    assert "\x1b[" not in text
    assert "\x1b[" in to_text(results()["verified"], color=True)


def test_text_lists_undeclared_changes_and_tool_calls():
    text = to_text(results()["side_effects"])
    assert "Changes nobody declared (frame: strict): 2" in text
    assert "! db/orders/2/status" in text and "! + db/refunds/2" in text
    assert "Tool calls: 1 recorded, 0 error(s)" in to_text(results()["verified"])


def test_json_is_the_full_result():
    data = json.loads(FORMATS["json"](results()["false_success"]))
    assert data["statewitness_result"] == 1 and data["verdict"] == "FALSE_SUCCESS"
    assert data["checks"][0]["cause_code"] == "tool_error_ignored"
    assert data["tool_calls"][0]["error"] == "gateway <down> | 503"


def test_junit_counts_failures():
    suite = ET.fromstring(to_junit(results()["false_success"]).split("\n", 1)[1])
    assert suite.get("tests") == "5" and suite.get("failures") == "4"
    failing = [case for case in suite if case.find("failure") is not None]
    assert "gateway <down> | 503" in failing[0].find("failure").text
    ok = ET.fromstring(to_junit(results()["verified"]).split("\n", 1)[1])
    assert ok.get("failures") == "0"
    soft = ET.fromstring(to_junit(results()["unverifiable"]).split("\n", 1)[1])
    assert soft.get("tests") == "1" and soft.get("failures") == "1"


def test_markdown_escapes_table_cells():
    text = to_markdown(results()["false_success"])
    assert "gateway <down> \\| 503" in text
    assert text.startswith("## ❌ StateWitness: FALSE_SUCCESS")
    assert "### Changes nobody declared (2)" in to_markdown(results()["side_effects"])


def test_html_is_self_contained_and_escaped():
    page = to_html(results()["false_success"])
    assert page.startswith("<!doctype html>") and "</html>" in page
    assert "gateway &lt;down&gt; | 503" in page and "<down>" not in page
    assert "http://" not in page and "https://" not in page and "<script" not in page
    assert "&lt;boom&gt;" in to_html(results()["unverifiable"])
    hostile = judged([{"changed": "db/orders/1/status", "name": "<script>alert(1)</script>"}], BEFORE, BEFORE)
    assert "<script>" not in to_html(hostile)
