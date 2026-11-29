# Policy reference

The policy file says what the team meant to grant. It is YAML or JSON. Every key is optional, and an unknown key is an error.

```yaml
agent: refund-agent
grant:
  - get_order
  - refund_order
  - "report_*"
limits:
  refund_order:
    amount_cents: {min: 1, max: 10000}
    reason: {max_length: 200}
  send_email:
    to: {pattern: "@example\\.com$"}
  deploy:
    target.env: {one_of: [dev, staging]}
  run_sql:
    query: {not_pattern: "(?i)\\b(drop|truncate)\\b"}
    admin_override: {forbidden: true}
risk:
  export_all_orders: high
  list_orders: low
accept_unused:
  - refund_order
```

## `agent`

The name shown in reports. `--agent` on the command line wins over it.

## `grant`

The allowlist: a list of tool names. `*`, `?` and `[abc]` work as in file names. Matching is case-sensitive.

- With `grant`, a call to a tool outside the list is `UNGRANTED_CALL`. A tool in the list that was never called is `UNUSED_GRANT`. A tool the server offers outside the list is `EXPOSED_UNGRANTED`. An entry that matches no offered tool is `STALE_GRANT`.
- Without `grant`, every tool in the catalog counts as granted. This answers "what does the agent hold today".
- `grant: []` is an allowlist that grants nothing.

## `limits`

A map from tool name to argument name to rules. The tool name may use wildcards. An argument name may be a dotted path into nested arguments, such as `target.env`.

| Rule | Breaks when |
| --- | --- |
| `min: N` | the value is below N, or is not a number |
| `max: N` | the value is above N, or is not a number |
| `one_of: [...]` | the value is not in the list |
| `not_one_of: [...]` | the value is in the list |
| `pattern: REGEX` | the value is not a string, or the regular expression is not found in it |
| `not_pattern: REGEX` | the value is a string and the regular expression is found in it |
| `max_length: N` | a string, list or map is longer than N |
| `forbidden: true` | the argument is passed at all |

Regular expressions use Python syntax and search anywhere in the value. Anchor with `^` and `$` to match the whole value.

A call that failed still counts: the agent tried it. An argument that is not passed breaks no `forbidden` rule. For every other rule a limit that cannot be evaluated is never a pass. It is one `LIMIT_UNCHECKABLE` finding per tool, argument and reason, and it happens when:

- the call was recorded with `--no-arguments`, so the value was redacted;
- the argument is not in the recorded call;
- the value cannot be compared, for example a string where `min` or `max` needs a number.

`LIMIT_UNCHECKABLE` never fails the gate by itself, not even with `--strict`. It makes the result `INCONCLUSIVE` (exit code 2) instead of `PASS`. A real `LIMIT_EXCEEDED` or any other failing finding still gives `FAIL`. The headline and every report format say how many limit checks were done and how many could not be. The grant result for each tool (used, unused, not granted) is reported as before.

Each broken limit is one `LIMIT_EXCEEDED` finding per tool, argument and rule, with the count and up to three example calls.

## `risk`

A map from tool name to `high`, `medium` or `low`. It replaces the level taken from the server's annotations. Use it when the server's hint is wrong or missing, for example a bulk export marked read-only. Names are exact, with no wildcards.

The level decides how serious an unused grant is:

| Level | `UNUSED_GRANT` | `EXPOSED_UNGRANTED` |
| --- | --- | --- |
| high | high, fails the gate | medium |
| medium | medium, fails with `--strict` | medium |
| low | low | low |

## `accept_unused`

A list of tool names, with wildcards, that are granted on purpose and rarely called: a rollback tool, a break-glass tool. An unused grant that matches is shown as `unused, accepted` and is not a finding.

## The suggested file

`grantwitness audit ... --suggest FILE` writes a policy that grants only the tools that were called. It keeps your `limits`, `risk` and `accept_unused`. It lists, as comments, the calls that had no grant, the tools that were never called, and the range of each numeric argument seen. It loads as a valid policy file. Review it before you adopt it.
