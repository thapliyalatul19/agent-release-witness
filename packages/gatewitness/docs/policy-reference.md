# Policy reference

A policy is a YAML or JSON file. Paths in it are relative to the policy file,
unless you pass `--root DIR` to `gatewitness check`.

Every key is checked. An unknown key stops the run with exit code 64.

## Top level

| Key | Required | Default | Meaning |
|---|---|---|---|
| `checks` | yes | | A list with at least one check. |
| `release` | no | empty | A label shown in every report. |
| `fail_on` | no | `high` | The lowest level that blocks: `high`, `medium` or `low`. Each check may set its own. |
| `max_age_hours` | no | none | Evidence older than this is stale. Each check may set its own. |
| `max_waiver_days` | no | `90` | A waiver that expires more than this many days from today is ignored. |
| `waivers` | no | none | A list of waivers. |

## A check

| Key | Required | Default | Meaning |
|---|---|---|---|
| `id` | yes | | A unique name. Waivers refer to it. |
| `files` | yes | | A path, a glob, or a list of them. `**` matches folders at any depth. |
| `kind` | no | any | One of the formats printed by `gatewitness formats`. With a kind set, a file of another kind is `WRONG_KIND`. |
| `required` | no | `true` | When `false`, the check is `SKIPPED` if no file matches. If a file does match, it is judged in full. |
| `min_files` | no | `1` | The check is incomplete when fewer files match. |
| `fail_on` | no | the policy's | The lowest level that blocks for this check. |
| `max_age_hours` | no | the policy's | The age limit for this check. |
| `severity` | no | none | A map from a finding code to a level, for this check only. |

Set `kind` on every check. Without it, any readable file satisfies the check,
and a passing test report could stand in for a result that was never produced.

```yaml
checks:
  - id: outcome
    kind: statewitness
    files:
      - evidence/refund/*.json
      - evidence/cancel/*.json
    min_files: 2
    max_age_hours: 12
    fail_on: medium
    severity:
      HONEST_FAILURE: high
```

## A waiver

| Key | Required | Meaning |
|---|---|---|
| `check` | yes | The `id` of a check in this policy. |
| `code` | yes | The finding code, exactly as the report prints it. |
| `subject` | no | What the finding is about: a tool name, a spec name, a test name. A glob is allowed. The default `*` matches every subject. |
| `reason` | yes | Why this is acceptable for now. |
| `owner` | yes | Who accepted it. |
| `expires` | yes | The last day the waiver works, as `YYYY-MM-DD`. |

```yaml
checks:
  - id: permissions
    kind: grantwitness
    files: evidence/grantwitness.json
waivers:
  - check: permissions
    code: UNUSED_GRANT
    subject: delete_customer
    reason: The grant is removed in 1.4.1, tracked as SHOP-212.
    owner: payments-lead
    expires: 2026-12-02
```

How waivers behave:

- A waiver works through the end of its `expires` date and stops the next day.
  The finding then blocks again, and the report says the waiver expired.
- A waiver that expires more than `max_waiver_days` from today is ignored, and
  the report says so. This stops a waiver dated years ahead.
- A waiver applies only to a finding that would block. It cannot cover
  `MISSING_EVIDENCE`, `STALE_EVIDENCE`, `UNREADABLE_EVIDENCE`, `WRONG_KIND` or
  `INCONCLUSIVE_EVIDENCE`.
- A waiver that matched nothing is listed as unused, so it can be removed.
- When an active and an expired waiver both match, the active one is used.

## Reasons a check is incomplete

| Code | Meaning |
|---|---|
| `MISSING_EVIDENCE` | No file matched, or fewer than `min_files` matched. |
| `UNREADABLE_EVIDENCE` | The file is empty, not UTF-8, not valid JSON or XML, or not a known format. |
| `WRONG_KIND` | The file is readable but is not the `kind` the check names. |
| `STALE_EVIDENCE` | The file is older than `max_age_hours`. |
| `INCONCLUSIVE_EVIDENCE` | The tool that wrote the file could not decide. |

## How the verdict is formed

1. A check is `BLOCKED` when a finding blocks and no active waiver covers it.
2. Otherwise it is `INCOMPLETE` when it has any reason from the table above.
3. Otherwise it is `PASS`, or `SKIPPED` for an optional check with no file.

The release is `BLOCKED` if any check is, else `INCOMPLETE` if any check is,
else `PASS`. If every check is optional and none found a file, the release is
`INCOMPLETE`, because nothing was read.

A finding blocks when its level is at or above `fail_on`. A finding that its
own tool already marked as failing that tool's gate also blocks, unless the
policy sets a `severity` for its code.

## A policy in JSON

```json
{
  "release": "refund-agent 1.4.0",
  "checks": [
    {"id": "tests", "kind": "junit", "files": "reports/*.xml", "max_age_hours": 24}
  ]
}
```
