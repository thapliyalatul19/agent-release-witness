# Copyright 2026 Atul Thapliyal
# SPDX-License-Identifier: Apache-2.0
"""Print the timeline and findings of an evidence.json as plain text (a convenience for this page)."""
import json
import sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
print(f"trace {d['trace_id']}  {d['span_count']} spans  mapping: {d['mapping_state']}")
for e in d["timeline"]:
    print(f"  +{e['start_offset_ns'] / 1e9:5.1f}s  {e['service']:<19} {e['operation']:<20} {e['kind']:<8} {e['status']}")
for f in d["findings"]:
    print(f"  finding  {f['code']}")
for o in d["operations"]:
    print(f"  operation {o['id']}: {o['attempts']} attempts, {o['receipt_count']} receipts, outcome {o['outcome']}")
