# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""The per-session facts reader: threads, the cache-lifetime split, compaction, tool results, waits, start blocks.

Fixtures are synthetic (insight_fixtures.py). No text from a transcript is kept by the reader.
"""

from agent_release_witness.traces.session_facts import (FLAG_COMPACT, FLAG_QUEUED, NO_VALUE, extract_session_facts,
                                                        scan_activity, session_files, timestamp_ns)
from insight_fixtures import ALL_MARKERS, COMMAND_MARKER, Session, sid, stamp, tool
from agent_release_witness.traces.model import iso_to_ns


def test_timestamp_fast_path_matches_the_reference_parser():
    for seconds in (0, 1.5, 59.999, 3_600.25, 86_399.001, 90_000):
        line = ('{"a":1,"timestamp":"%s","b":2}' % stamp(seconds)).encode()
        assert timestamp_ns(line) == iso_to_ns(stamp(seconds))
    assert timestamp_ns(b'{"no":"stamp"}') is None
    assert timestamp_ns(b'{"timestamp":"2026-03-10T01:02:03+02:00"}') == iso_to_ns("2026-03-10T01:02:03+02:00")


def test_threads_are_kept_apart_and_calls_counted_once_per_message_id(tmp_path):
    s = Session(sid(1))
    s.call(0, "m0", plain=3, write=100, read=50, out=7, split=(60, 40))
    s.call(1, "m0", plain=3, write=100, read=50, out=9, split=(60, 40))   # the same message streamed on a second line
    s.call(10, "m1", write=10, read=150)
    path = s.write(tmp_path)
    sub = Session(sid(1), sidechain=True, agent="agent-z")
    sub.call(5, "q0", write=999)
    sub.write(tmp_path / sid(1) / "subagents", name="agent-z.jsonl")
    facts = extract_session_facts(path)
    main = facts.main
    assert main.calls == 2 and list(main.out) == [9, 5]                    # the line with the most output wins
    assert list(main.write_5m) == [60, NO_VALUE] and list(main.write_1h) == [40, NO_VALUE]
    assert [t.agent for t in facts.sub_threads()] == ["agent-z"] and facts.sub_threads()[0].calls == 1
    assert session_files(path)[0] == path and len(session_files(path)) == 2


def test_between_call_records_become_flags_and_compaction_clears_carried_results(tmp_path):
    s = Session(sid(1))
    s.call(0, "m0", tools=[tool("t1", "Read")])
    s.result(1, "t1", 500)
    s.attach(2, "queued_command")
    s.call(3, "m1")
    s.compact_boundary(4)
    s.call(5, "m2")
    facts = extract_session_facts(s.write(tmp_path))
    main = facts.main
    assert list(main.flags) == [0, FLAG_QUEUED, FLAG_COMPACT]
    assert list(main.carried_chars) == [0, 0, 0] and main.compact_records == 1
    assert facts.tools["Read"].sizes[0] == 500


def test_long_calls_are_kept_as_category_only_and_no_text_is_kept(tmp_path):
    s = Session(sid(1))
    s.prompt(0)
    s.blob()
    s.call(1, "m0", text=COMMAND_MARKER, tools=[tool("w1", "Bash", command=f"sleep 600 {COMMAND_MARKER}"),
                                                tool("w2", "Bash", command="make", run_in_background=True)])
    s.result(700, "w1", 40)
    s.result(2_000, "w2", 40)
    facts = extract_session_facts(s.write(tmp_path), min_wait_s=300)
    assert [(w.tool, w.category) for w in facts.waits] == [("Bash", "sleep_or_poll")]
    assert facts.background_shell_calls == 1
    assert facts.main.last_text_chars == len(COMMAND_MARKER)
    for marker in ALL_MARKERS:
        assert marker not in repr(facts.__dict__) and marker not in repr(facts.main.__dict__)


def test_activity_callback_sees_every_record_and_scan_activity_matches_it(tmp_path):
    s = Session(sid(1))
    s.prompt(0)
    s.snapshot(30)
    s.attach(60, "date")
    s.call(90, "m0")
    path = s.write(tmp_path)
    seen = []
    extract_session_facts(path, on_activity=seen.append)
    again = []
    scan_activity(path, again.append)
    assert seen == again and len(seen) == 4 and seen[-1] == iso_to_ns(stamp(90))
