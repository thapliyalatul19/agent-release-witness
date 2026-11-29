# Spec reference

A spec is a YAML or JSON file. Relative paths in it are resolved against the
spec's own folder, or against `--root DIR` when you pass it.

```yaml
version: 1                  # optional; this release reads version 1
name: refund-order-1001     # optional; default is the file name
description: free text      # optional; shown in the HTML report
state: {...}                # required: what to read
claim: {...}                # how the agent reports success (default: exit code 0)
expect: [...]               # the changes that must happen
allow: [...]                # paths that may change without being listed
ignore: [...]               # paths that are never read into state
redact: [...]               # paths whose values are hidden in reports
frame: strict               # strict (default) or open
settle: {...}               # wait for late writes
evidence: {...}             # the MCP call log
```

An unknown key anywhere is an error. `statewitness validate spec.yaml` lists
every mistake at once and then tries each resource.

## Paths

State is one tree. The first segment of a path is the resource name you chose
under `state`. Segments are joined with `/`.

| Resource kind | Path shape |
|---|---|
| sqlite (tables) | `db/<table>/<primary key>/<column>` |
| sqlite (query with `key`) | `db/<key value>/<column>` |
| dir | `outbox/<sub folder>/<file name>/<json field>` |
| file | `cfg/<json field>` |
| http | `api/status`, `api/body/<json field>` |

`*` matches one segment. `**` matches any number of segments, including none.
`email-*.json` style globs work inside a segment. A composite primary key is
written `1|A-1`. A `/` inside a key is written `%2F`. List items are addressed
by position: `cfg/tags/0`.

## state

Each entry needs exactly one of `sqlite`, `file`, `dir`, `http`, `command`.

```yaml
state:
  db:
    sqlite: shop.db
    tables: [orders, refunds]     # optional: only these tables
    exclude: [sessions]           # optional: all tables but these
    timeout: 5                    # optional: seconds to wait on a locked database

  paid_total:
    sqlite: shop.db
    query: SELECT SUM(total_cents) FROM orders WHERE status = 'paid'
    scalar: true                  # first column of the first row

  open_orders:
    sqlite: shop.db
    query: SELECT id, status FROM orders WHERE status != 'closed'
    key: id                       # rows keyed by this column (or a list of columns)

  config:
    file: settings.json
    as: json                      # hash (default), text, lines, json

  outbox:
    dir: outbox
    as: json                      # hash (default), text, lines, json
    glob: "**/*.json"             # default: every file

  ticket:
    http: https://staging.example.com/api/tickets/42
    headers: {Authorization: "Bearer ${API_TOKEN}"}
    as: json                      # json (default) or text
    timeout: 10

  rows:
    command: ["psql", "-At", "-c", "select json_agg(t) from orders t"]
    as: json                      # text (default), lines, json
    timeout: 30
    allow_fail: false             # true: a non-zero exit is not an error
```

- The SQLite database is opened read-only. Tables with no primary key are keyed by `rowid`. Binary cells become `{"$blob": <hash>, "size": n}`.
- `${NAME}` is replaced with an environment variable in file paths, URLs, headers and commands. An unset variable is an error.
- A `command` given as a list runs without a shell. Given as one string it runs through the shell. It runs in the spec's root folder. Only use commands that read.
- A resource that does not exist yet (no file, no folder, no database) is normal state. It is recorded as absent with a warning.
- A resource that exists and cannot be read ends the run as `UNVERIFIABLE`.

## claim

How to tell whether the agent said it succeeded. All conditions given must hold.

```yaml
claim:
  exit_code: 0                    # default when claim is left out
  stdout_regex: '^DONE'           # searched in the command's output, multi-line
  file: result.json               # a JSON file the agent writes
  field: result.status            # dot path inside that file
  equals: ok                      # value or matcher; default: the field exists
```

With `statewitness check`, pass `--claim success` or `--claim failure`.
In Python, call `run.claim(success=...)`.

## expect

Each item has exactly one kind.

| Kind | Passes when | Extra keys |
|---|---|---|
| `changed: path` | the value at the path differs between the snapshots | `from`, `to`, `count`, `via` |
| `added: path` | entries matching the path exist after and not before | `where`, `count`, `via` |
| `removed: path` | entries matching the path exist before and not after | `where`, `count`, `via` |
| `value: path` | the value after the run matches | `equals` (required), `via` |
| `call: tool` | the call log has matching calls | `args`, `ok`, `count` |
| `unchanged: path` | nothing at or below the path changed | |

Every item also takes `name`, the label shown in reports.

- `count` is a number or `{min: n, max: m}`. The default for `added` and `removed` is exactly 1. For `changed` and `call` it is at least 1.
- `unchanged` is a guard, not work. A failed guard gives `SIDE_EFFECTS`, even under `frame: open`.
- `via` names the tool that should cause the change: a tool name, or `{tool: name, args: {...}}`. It is only used to explain a result. See cause codes in the README.

### Matching values

`from`, `to`, `where`, `equals` and `args` take a plain value or a matcher.

- A plain mapping matches as a subset: `{order_id: 1001}` matches a row with more columns.
- A plain list must match item by item.
- `true` equals `1`, because SQLite stores booleans as integers.

| Matcher | Matches |
|---|---|
| `{$any: true}` / `{$any: false}` | the value exists / does not exist |
| `{$regex: "^re"}` | a string that contains the pattern |
| `{$gt: n}`, `{$gte: n}`, `{$lt: n}`, `{$lte: n}` | comparisons; combine them in one mapping for a range |
| `{$in: [a, b]}` | any of the listed values |
| `{$contains: x}` | a string containing `x`, a list with item `x`, or a mapping with key `x` |
| `{$not: v}` | anything that does not match `v` |

## allow, ignore, redact, frame

- `ignore`: paths removed from both snapshots. Use it for timestamps and counters.
- `allow`: changes at or below these paths are reported as `allowed` and never fail a run.
- `redact`: values at or below these paths are replaced with `[redacted]` in every report. The comparison still uses the real value.
- `frame: strict` (default): a change that no passing check claims and no `allow` covers is `unexpected`, and the verdict is `SIDE_EFFECTS`. `frame: open` reports it as `unlisted` and does not fail.

Each observed change gets one status: `expected`, `allowed`, `related` (near a failed check), `unexpected` or `unlisted`.

## settle

For systems that finish writing after the agent returns.

```yaml
settle:
  wait: 1.0        # always wait this long before the second snapshot
  timeout: 15      # then re-check until VERIFIED or this many seconds pass
  interval: 0.5    # time between re-checks
```

Re-checking only happens when the agent claimed success.

## evidence

```yaml
evidence:
  mcp_calls: calls.jsonl
```

`statewitness run` deletes this file before the run and sets
`STATEWITNESS_CALL_LOG` for the agent's process, so a `statewitness tap`
started by the agent writes to it without a `--log` flag. Several tapped
servers may append to the same file.

Each line is one finished tool call:

```json
{"ts": "2026-11-17T06:15:32.338+00:00", "tool": "refund_order", "arguments": {"order_id": 1001, "amount_cents": 4999}, "duration_ms": 4.7, "ok": true, "error": null, "result": "{\"ok\": true}"}
```

A call that never got a response before the server stopped has `"incomplete": true`.
You can write this file yourself from any tool layer; only `tool` is required.

## Commands

| Command | What it does |
|---|---|
| `statewitness run SPEC -- CMD...` | snapshot, run the command, snapshot, judge |
| `statewitness snapshot SPEC -o FILE` | save the current state |
| `statewitness check SPEC --before FILE [--claim success\|failure]` | judge the current state against a saved snapshot |
| `statewitness learn SPEC -- CMD...` | run a known-good command and print an `expect` block |
| `statewitness validate SPEC` | check the spec and try every resource once |
| `statewitness tap [--log FILE] -- SERVER CMD...` | record MCP tool calls of a stdio server |
| `statewitness demo [--scenario NAME] [--list] [--html DIR] [--workdir DIR] [--export DIR]` | the bundled scenarios |

`run` and `check` take `--json`, `--md`, `--junit`, `--html` (report files),
`--calls FILE`, `--no-color` and `--no-step-summary`. `run` also takes
`--timeout SECONDS` and `--quiet`. Use `snapshot` and `check` when the agent
does not run as one command, for example a human-triggered workflow.
