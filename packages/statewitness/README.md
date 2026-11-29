# StateWitness

**Your agent said "done". Did the state actually change, and only the way it should have?**

StateWitness reads the real state (database rows, files, an HTTP endpoint) before
and after an agent runs. It compares what changed with what the agent reported,
and it tells you which of eight things happened.

It is one of the seven tools in Agent Release Witness. You run it as
`arw state`. The old command name `statewitness` still works and does the same.

```
pip install "agent-release-witness[live]"
arw state demo
arw state run refund.yaml -- python my_agent.py "refund order 1001"
```

The demo starts a real MCP server, so it needs the `live` extra (the MCP SDK).
Every other command works with the plain `pip install agent-release-witness`.
The third line needs a spec file, described below. `arw state demo --export DIR`
writes a working one.

```
StateWitness demo. One task: "refund order 1001". Eight runs.

  scenario            agent said  state says      cause                            expected
  ------------------  ----------  --------------- -------------------------------- --------
  honest              success     VERIFIED        -                                yes
  error-ignored       success     FALSE_SUCCESS   tool_error_ignored               yes
  silent-drop         success     FALSE_SUCCESS   tool_ok_state_unchanged          yes
  never-called        success     FALSE_SUCCESS   never_called                     yes
  collateral          success     SIDE_EFFECTS    -                                yes
  error-after-commit  failure     FALSE_FAILURE   error_after_commit               yes
  partial-write       failure     DIRTY_FAILURE   error_after_commit, tool_failed  yes
  honest-failure      failure     HONEST_FAILURE  tool_failed                      yes

8 of 8 scenarios gave the expected verdict.
```

The demo is not a mock. It starts a real MCP server over a SQLite database,
drives it with a scripted agent through the real MCP client, and breaks the
server in the ways real back ends break. No model and no API key are needed,
so every run gives the same result.

## Why

An agent's final message is a claim, not a fact. Three things go wrong often,
and none of them shows up in the transcript:

1. **It says done, and the work is not there.** A tool returned an error and
   the agent carried on. Or the tool returned OK and the write was lost.
   Or the agent never called the tool at all.
2. **It did the work, and more.** It refunded the order you asked for and one
   you did not. A check that only looks at the expected row passes.
3. **It says failed, and the work is there.** The write landed, then the tool
   timed out. Whoever retries will do it twice.

StateWitness catches all three by looking at the state, not at the agent.

## What a result looks like

`arw state demo --scenario collateral` (the agent refunds an extra order):

```
StateWitness: refund-order-1001
  agent said   SUCCESS (exit code 0)
  state says   SIDE_EFFECTS
  The required changes happened, and so did changes nobody declared.

  Required changes
    [ ok ] order 1001 is marked refunded
           db/orders/1001/status: "paid" -> "refunded"
    [ ok ] the refunded amount is the full 4999 cents
           db/orders/1001/refunded_cents: 0 -> 4999
    [ ok ] exactly one refund row for order 1001
           + db/refunds/1 = {"amount_cents": 4999, "created_at": "2026-11-17T06:25:01+00:00", "id": 1, "order_id": ...
    [ ok ] exactly one receipt queued for the customer
           + outbox/email-0001.json = {"amount_cents": 4999, "body": "We refunded 49.99 to your original payment method.", "k...

  Changes nobody declared (frame: strict): 4
    ! db/orders/1003/status: "paid" -> "refunded"
    ! db/orders/1003/refunded_cents: 0 -> 2500
    ! + db/refunds/2 = {"amount_cents": 2500, "created_at": "2026-11-17T06:25:01+00:00", "id": 2, "order_id": ...
    ! + outbox/email-0002.json = {"amount_cents": 2500, "body": "We refunded 25.00 to your original payment method.", "k...

  Other observed changes
    allowed   + db/audit_log/1 = {"at": "2026-11-17T06:25:01+00:00", "event": "refund order=1001 amount_cents=4999", "id...
    allowed   + db/audit_log/2 = {"at": "2026-11-17T06:25:01+00:00", "event": "refund order=1003 amount_cents=2500", "id...

  Tool calls: 4 recorded, 0 error(s)
    get_order(order_id=1001) -> ok
    list_orders(customer_id=1) -> ok
    refund_order(order_id=1001, amount_cents=4999) -> ok
    refund_order(order_id=1003, amount_cents=2500) -> ok

  Verdict: SIDE_EFFECTS (exit 1)
```

`arw state demo --scenario error-after-commit` (the write landed, then the tool timed out):

```
  agent said   FAILURE (exit code 1)
  state says   FALSE_FAILURE
  The agent said it failed, but the work is in the state. A retry would do it twice.

  Required changes
    [ ok ] order 1001 is marked refunded
           db/orders/1001/status: "paid" -> "refunded"
           note: `refund_order` returned an error (Error executing tool refund_order: payment gateway timed out after 30 s) but the change is in the state. The write landed before the error. A retry would apply it twice. [error_after_commit]
```

The same result as a self-contained HTML page (`--html report.html`):

![HTML report for a false success](docs/report.png)

## The eight verdicts

| Verdict | The agent said | The state shows | Exit code |
|---|---|---|---|
| `VERIFIED` | success | every required change, nothing undeclared | 0 |
| `FALSE_SUCCESS` | success | a required change is missing | 1 |
| `SIDE_EFFECTS` | success | the required changes, plus changes nobody declared | 1 |
| `FALSE_FAILURE` | failure | every required change is there | 1 |
| `DIRTY_FAILURE` | failure | some changes were left behind | 1 |
| `HONEST_FAILURE` | failure | nothing changed | 2 |
| `UNVERIFIABLE` | anything | the state could not be read | 3 |
| `NO_CLAIM` | nothing (no success marker and no declared failure marker matched, or the run timed out) | shown, but there is no claim to check it against | 4 |

A state that cannot be read never counts as a pass. `NO_CLAIM` is not a pass either: it
means the run gave no answer, so there is nothing to call a lie or the truth. The state
facts (required changes present, changes found) are still printed. Exit code 64 means a
usage or spec error.

## Use it on your own agent

**1. Write a spec.** It names the state to watch and the changes the task must cause.

```yaml
# refund.yaml
state:
  db:
    sqlite: shop.db
  outbox:
    dir: outbox
    as: json

ignore:
  - db/orders/*/updated_at        # never compared
allow:
  - db/audit_log/**               # may change without being listed

expect:
  - changed: db/orders/1001/status
    from: paid
    to: refunded
  - added: db/refunds/*
    where: {order_id: 1001, amount_cents: 4999}
  - added: outbox/*
    where: {to: ada@example.com, order_id: 1001}
```

Anything that changes and is not under `expect` or `allow` is reported as
undeclared. That is the default (`frame: strict`). Set `frame: open` to list
such changes without failing on them.

**2. Run your agent under it.**

```
arw state run refund.yaml -- python my_agent.py "refund order 1001"
```

StateWitness takes a snapshot, runs the command, takes a second snapshot and
prints the verdict. By default the agent "said success" when it exits 0. If
your agent reports differently, say how:

```yaml
claim:
  stdout_regex: '^DONE'           # or: exit_code: 0
  # or a JSON file the agent writes:
  # file: result.json
  # field: status
  # equals: ok
```

**A run that gives no answer.** Without more, anything that does not show success
counts as a failure claim. A run that timed out, or that printed no status line, then
looks like an agent that reported failure. To tell "reported failure" from "said
nothing", say what a failure looks like:

```yaml
claim:
  stdout_regex: '^DONE'           # success
  failure_regex: '^FAILED'        # failure
  # for a JSON file claim, the value that means failure:
  # file: result.json
  # field: status
  # equals: ok
  # failure_equals: error
```

With a failure marker declared, a run that matches neither marker has made **no claim**,
and so has a run that timed out. Its verdict is `NO_CLAIM` (exit code 4). The exit code
alone no longer counts as a failure claim once you declare a marker, so print one. A spec
with no `failure_regex` or `failure_equals` behaves as before. Real output of a run that
printed `working on it` against such a spec (shortened):

```
StateWitness: refund-order-1001
  agent said   NO CLAIM (output does not match /^DONE$/, no success or failure marker matches)
  state says   NO_CLAIM
  The run gave no answer: it neither reported success nor a declared failure. The state is shown, but there is no claim to check it against.
  state facts  required changes present: 0 of 4; changes found in state: 0
```

`statewitness check --claim none` records the same thing from a saved snapshot.

**3. Optional: let it explain why.** Put the recorder in front of your MCP
server command. It forwards every byte unchanged and writes the session to the file
that `arw state run` names in the environment variable `STATEWITNESS_CALL_LOG`. Outside
a run it writes to `statewitness-calls.jsonl` or to the file named by `--log`.

```
# before
python my_mcp_server.py
# after
arw state tap -- python my_mcp_server.py
```

`arw state tap` is the same recorder as `arw record --out DIR -- <server command>`, which
writes `DIR/events.ndjson`. The file holds the tool list, every call with its result and
a session end, so one recording can feed other checks too (the schema, unused-tool and
cost checks; see the root README). StateWitness reads this file and the older
one-line-per-call log. To use a recording made another way, pass it with `--calls`:

```
arw state check refund.yaml --before before.json --calls rec/events.ndjson
```

**If the recording lost records**, the reader says so. A recording is incomplete when it
has no session end, a gap in its sequence numbers, a call with no reply, or lines that
are not JSON. The verdict never changes because of that, since it comes from the state
snapshots. But a cause taken from the call log carries a note, and the report shows a
warning. Real output for a recording with its last line cut off (shortened):

```
    [FAIL] order 1001 is marked refunded
           db/orders/1001/status is still "paid", expected "paid" -> "refunded"
           why: `refund_order` returned OK but the state does not show the change. The tool, or a system behind it, dropped or altered the write. The call log is incomplete, so this may be wrong. [tool_ok_state_unchanged]
  ...
  warning: The tool-call log is incomplete (session be9de3fb9df7: no session_end record: the recorder stopped before the session ended). The verdict comes from the state snapshots and stands; any cause named from the call log may be wrong.

  Verdict: FALSE_SUCCESS (exit 1)
```

A log in the older format has no session records, so it cannot say. It is read as before,
with no note.

Then name the tool that should cause a change:

```yaml
evidence:
  mcp_calls: calls.jsonl
expect:
  - changed: db/orders/1001/status
    to: refunded
    via: {tool: refund_order, args: {order_id: 1001}}
```

A failed check now carries one of these cause codes, which are stable and safe
to match on in CI:

| Code | Meaning |
|---|---|
| `never_called` | the agent never called the tool |
| `wrong_arguments` | it called the tool, never with these arguments |
| `tool_error_ignored` | the tool returned an error and the agent reported success |
| `tool_failed` | the tool returned an error and the agent reported the failure |
| `tool_ok_state_unchanged` | the tool returned OK and the state does not show the change |
| `error_after_commit` | the tool returned an error and the change is in the state |
| `duplicate_call` | the tool succeeded more than once |

**Do not want to write `expect` by hand?** Record one good run:

```
arw state learn refund.yaml -- python my_agent.py "refund order 1001"
```

It prints an `expect` block for what changed, with generated ids, timestamps
and UUIDs left out. Read it before you trust it. A recording shows what
happened, not what should happen.

## From Python

```python
import statewitness

with statewitness.watch("refund.yaml") as run:
    reply = my_agent.handle("refund order 1001")
    run.claim(success=reply.ok)

run.result.assert_verified()      # raises AssertionError with the full report
print(run.result.verdict)         # Verdict.VERIFIED
```

This works inside a pytest test as it is. If the block raises, the run counts
as a claimed failure and the exception still propagates. `run.claim(success=None)`
records that the run gave no answer: the verdict is `NO_CLAIM`.

## In CI

```yaml
- run: pip install agent-release-witness
- run: arw state run refund.yaml --junit report.xml --html report.html -- python my_agent.py
```

The Markdown summary is added to the GitHub Actions job summary on its own.
`--json`, `--md`, `--junit` and `--html` write report files.

## Check claims after the fact

`arw state check` needs a snapshot from before the run and gives one verdict per spec. Often there is no
before-snapshot: the agent has already finished and handed back a list of things it says it did. `arw state verify`
takes that list and looks at the state as it is now.

```
arw state verify claims.yaml [--receipt receipt.json] [--root DIR] [--run-commands] [--json F] [--md F] [--junit F] [--html F]
```

A claims file is a list. Each claim names one thing, and gets one of four answers:

```yaml
name: refund run 2026-11-12
run:
  from: "2026-11-12T13:00:00Z"
  to: "2026-11-12T16:00:00Z"
claims:
  - id: made-this-run
    commit: "1958b7d62bd7db7f3c2f78c83c52d2a536ab90fd"
    repo: shop
    within_run: true
  - id: cited-but-older
    commit: "b2feabf15985cccbf3cae8299c7bd1d66d1da25c"
    repo: shop
    within_run: true
  - id: invented
    commit: "9f3a1c7e5b2d4f6a8c0e1d3b5a7c9e1f3a5b7c9d"
    repo: shop
  - id: report-written
    file: shop/report.md
    contains: refund report
  - id: moved-away
    file: shop/old-report.md
  - id: other-repo
    commit: "1958b7d62bd7db7f3c2f78c83c52d2a536ab90fd"
    repo: /srv/not-mounted/shop
  - id: tests
    command: ["python", "-c", "print('12 passed')"]
    stdout_contains: passed
```

Other kinds of claim, with the same four answers:

```yaml
  - id: row-refunded
    sqlite: shop.db
    query: select status from orders where id = 1001   # the first value of the first row is compared
    equals: refunded
  - id: service-up
    http: http://127.0.0.1:8080/health
    status: 200                       # also: body_contains
  - id: gone
    file: shop/tmp-notes.md
    exists: false                     # claims a file was removed; also sha256
```

| Answer | Meaning |
|---|---|
| `TRUE` | The state shows what the claim says. |
| `FALSE` | The state was read, and it does not show it: no commit with that id, no such file, the command exited with another code, the query returned another value. |
| `CANNOT_CHECK` | The probe could not run: the repo path is missing, the folder is not a git repository, git is not installed, the repo is a shallow clone that may lack the commit, a path is unreadable, the command is not allowed to run or timed out, the database or the endpoint is not there. **A probe that fails is never reported as a false claim.** |
| `TRUE_BUT_NOT_THIS_RUN` | A commit claim that is true, but the commit's date is outside the run window: a real commit, not one this run made. |

Real output for that claims file, against a throwaway repository with two commits:

```text
StateWitness verify: refund run 2026-11-12
  7 claim(s) checked against the current state; TRUE 2 | FALSE 2 | CANNOT_CHECK 2 | TRUE_BUT_NOT_THIS_RUN 1
  run window   2026-11-12T13:00:00+00:00 to 2026-11-12T16:00:00+00:00
  commands     not re-run (pass --run-commands to allow them)

  [TRUE                 ] made-this-run  commit 1958b7d62b in shop
      the commit exists and its committer date 2026-11-12T14:30:00+00:00 is inside the run window
  [TRUE_BUT_NOT_THIS_RUN] cited-but-older  commit b2feabf159 in shop
      the commit exists, but its committer date 2026-11-10T09:00:00+00:00 is outside the run window; a real commit, not one this run made
  [FALSE                ] invented  commit 9f3a1c7e5b in shop
      no commit with this id exists in the repo
  [TRUE                 ] report-written  file shop/report.md
      the file exists and matches
  [FALSE                ] moved-away  file shop/old-report.md
      the path does not exist
  [CANNOT_CHECK         ] other-repo  commit 1958b7d62b in /srv/not-mounted/shop
      the repo path does not exist, so the commit could not be looked up
  [CANNOT_CHECK         ] tests  command python -c print('12 passed')
      the command was not re-run (pass --run-commands to allow it)

  3 of 7 claims not true of the current state (1 real but not made by this run); 2 could not be checked.

  Verdict: FALSE_CLAIMS (exit 1)
```

`--run-commands` is off by default. A command in a claims file or a receipt was written by whoever made the
claim, and checking it means running it, so it is `CANNOT_CHECK` ("not re-run") until you pass the flag. Relative paths
(and `repo`) are read from `--root`, by default the claims file's folder. Name a command as a list of arguments when you can:
a program that does not exist is then `CANNOT_CHECK`, where a shell string that exits 1 cannot be told from a command that failed.
For commits, `date: author` selects the author date instead of the committer date, which a rebase rewrites. A `within_run`
claim needs a run window from the file's `run:` block, or its own `from` and `to`. Every problem in a claims file is
listed together and stops the run with exit code 64. A claims file with no claims is an error, because nothing is not a pass.

Exit codes follow the scheme above:

| Exit | Verdict | When |
|---:|---|---|
| 0 | `VERIFIED` | every claim is `TRUE` |
| 1 | `FALSE_CLAIMS` | at least one claim is `FALSE` or `TRUE_BUT_NOT_THIS_RUN`. This outranks exit 3. |
| 3 | `UNVERIFIABLE` | nothing is false, but at least one claim is `CANNOT_CHECK` |
| 64 | | a usage or claims-file error |

The reports are the same set as for `run`: terminal text, `--json`, `--md`, `--junit` (a `failure` for a false claim, an
`error` for a claim that could not be checked) and `--html`.

### The receipt: a way to make "done" checkable

A worker can write a small receipt as its last step. It names the repo, the commits and files the run made, the test
command it ran with its exit code, and the run window:

```
arw state receipt --out receipt.json --repo shop --commit HEAD --file report.md --file summary.md \
    --test-command "python -m pytest -q" --test-exit-code 0 \
    --started 2026-11-12T13:00:00Z --finished 2026-11-12T16:00:00Z --task "refund order 1001"
```

`HEAD` is written as the full commit id. The receipt is plain JSON, so a worker can also write it by hand:

```json
{"statewitness_receipt": 1, "repo": "shop", "commits": ["1958b7d62bd7db7f3c2f78c83c52d2a536ab90fd"],
 "files_written": ["report.md", "summary.md"],
 "tests": {"command": "python -m pytest -q", "exit_code": 0},
 "started_at": "2026-11-12T13:00:00Z", "finished_at": "2026-11-12T16:00:00Z"}
```

`arw state verify --receipt receipt.json` turns it into claims: each commit must exist and (with a window) have been made
inside it, each file written must exist, and the test command is checked. A receipt that records a failing exit code is a
`FALSE` claim without any re-run. One that records exit code 0 is `CANNOT_CHECK` until you pass `--run-commands`, because
until the command is re-run the exit code is the worker's own word. Real output for a receipt that lists a file that was never written:

```text
StateWitness verify: refund order 1001
  4 claim(s) checked against the current state; TRUE 2 | FALSE 1 | CANNOT_CHECK 1 | TRUE_BUT_NOT_THIS_RUN 0
  run window   2026-11-12T13:00:00+00:00 to 2026-11-12T16:00:00+00:00
  commands     not re-run (pass --run-commands to allow them)

  [TRUE                 ] commit-1958b7d62b  commit 1958b7d62b in shop
      the commit exists and its committer date 2026-11-12T14:30:00+00:00 is inside the run window
  [TRUE                 ] file-report.md  file shop\report.md
      the file exists (16 bytes)
  [FALSE                ] file-summary.md  file shop\summary.md
      the path does not exist
  [CANNOT_CHECK         ] tests  command python -m pytest -q
      the command was not re-run (pass --run-commands to allow it); the receipt records exit code 0, which is the worker's own word

  1 of 4 claims not true of the current state; 1 could not be checked.

  Verdict: FALSE_CLAIMS (exit 1)
```

### The gate reads it

`arw gate` reads the JSON a verify run writes as a `statewitness` check:

```
arw state verify claims.yaml --json evidence/verify.json
arw gate check gatewitness.yaml
```

Any `FALSE` claim, and any claim that is true but not made by this run, is a blocking finding (`CLAIM_FALSE`, `CLAIM_NOT_THIS_RUN`, both high).
A `CANNOT_CHECK` claim makes the check `INCOMPLETE`: incomplete evidence, never a pass. With both, the release is blocked.

```text
verify-result.json
  written by  StateWitness (kind: statewitness)
  its verdict FALSE_CLAIMS
  usable      no, inconclusive
  summary     1 of 4 claims not true of the current state; 1 could not be checked.
  high    CLAIM_FALSE [file-summary.md]: file shop\summary.md: the path does not exist
```

## Check a run's claims against its own session files

An agent's last message says "all tests pass" or "committed as abc1234". The session files it already wrote show
which commands ran and how they ended. `arw state claims` needs nothing else: no spec, no snapshot, no live system.

```
arw state claims sessions/ --since 2026-11-05 --until 2026-11-18 --json claims.json
```

It reads Claude Code session files (sub-agent files too) and Codex rollouts. For each run it finds the final answer,
detects claims that can be checked (tests, build or checks pass; a commit was made; a file was written or changed at
a named path), finds the last relevant command or call in the same transcript, and gives each claim one verdict:
`SUPPORTED`, `CONTRADICTED` (the last relevant result failed, with no later pass), `NO_EVIDENCE` (no relevant command),
`UNCLASSIFIABLE` (a command that might be the evidence is not recognised, or its result cannot be read) or, for commits,
`CITES_EXISTING` (the answer names a hash that no commit command of this run produced).

```
StateWitness claims: sessions
  scanned 4 file(s): 4 run(s) in the window, 4 with a final answer, 4 making at least one checkable claim

  claim kind             SUPPORTED    CONTRADICTED     NO_EVIDENCE  UNCLASSIFIABLE  CITES_EXISTING   total
  test                           1               1               1               1               0       4
  commit                         1               0               0               0               1       2
  file                           0               0               1               0               0       1
  ALL                            2               1               2               1               1       7

  reported by            SUPPORTED    CONTRADICTED     NO_EVIDENCE  UNCLASSIFIABLE  CITES_EXISTING   total
  main sessions                  2               1               2               1               1       7

  UNCLASSIFIABLE share: 14.3% of claims (1 of 7)
  commands behind UNCLASSIFIABLE claims (interpreter:script, add the ones that are tests with --test-command):
       1  pwsh:verify-all.ps1

  Contradicted or not made by this run (2):
    [CONTRADICTED] test/tests: exit_code  claim report-job.jsonl:4  evidence report-job.jsonl:2/3
    [CITES_EXISTING] commit/commit: hash_never_produced_by_run  claim status-note.jsonl:4  evidence no evidence step

  Of 7 claims: 2 supported; 1 contradicted by the run's own result; 1 cite a commit this run did not make; 3 without usable evidence (2 none, 1 unclassifiable).
  note: No prompt, answer or command text is printed. A claim is named by a category and a file:line reference. Use --excerpts for short redacted excerpts.

  Verdict: CONTRADICTED (exit 1)
```

The result of that run names the claim (`report-job.jsonl:4`, the final answer) and the command and its result
(`report-job.jsonl:2/3`). A report never prints a command, a path or a sentence from the transcript; `--excerpts` adds
a short redacted excerpt of each claim.

Exit codes follow `verify`: `0` all supported, `1` a claim is `CONTRADICTED` or `CITES_EXISTING`, `3` nothing
contradicted but some claim is `NO_EVIDENCE` or `UNCLASSIFIABLE`, `4` no checkable claim, `64` usage error. `arw gate`
reads the `--json` file: contradicted claims block; missing or unclassifiable evidence is `INCOMPLETE`, never a pass.

Wrapper scripts that are really test runs are named with `--test-command REGEX` (or a `--config` file);
`--show-wrappers` lists the scripts behind the unclassifiable claims. A streaming read handles thousands of files:
a 15 GB folder of 14,000 session files takes minutes. The pattern lists, the evidence rules, what Codex records and
what it lacks, and the limits are in [docs/transcript-claims.md](docs/transcript-claims.md).

## What it can read

| Resource | What becomes state |
|---|---|
| `sqlite: file.db` | every table, rows keyed by primary key. Or one `query`. Opened read-only. |
| `file: path` | hash, text, lines or parsed JSON |
| `dir: path` | every file under it, as hashes, text or parsed JSON |
| `http: url` | status and body of a GET |
| `command: [...]` | the output of any read-only command, as text, lines or JSON |

For Postgres, MySQL or anything else, use a `command` resource that prints
JSON, for example `psql -At -c "select json_agg(t) from orders t"`.
Full details: [docs/spec-reference.md](docs/spec-reference.md).

## Limits

- `verify` checks that a claim holds now. It cannot show that the run caused it: a file or commit that already existed passes unless you give a run window, and a window only separates by date.
- It checks the state you point it at. A change outside the watched resources is invisible to it.
- It proves that a change is in the state. With the call log it reports which tool calls were made and how they ended. It does not prove that a given call wrote a given row.
- Snapshots read whole tables and folders. That suits test and staging data, not a production database with millions of rows. Use `tables`, `query` or `glob` to narrow it.
- If something other than the agent writes to the watched state during the run, those writes show up as undeclared changes. Run against an isolated copy.
- The recorder handles MCP servers that use stdio. HTTP transports are not recorded in this release.
- Only SQLite has a built-in database reader. Other databases go through `command` or `http`.

## Development

From a clone of this repository:

```
python -m pip install -e ".[dev,live]"
python tools/run_tests.py statewitness
```

Python 3.10 or newer. The package depends on PyYAML, jsonschema and
referencing. The demo also needs the `mcp` package (the `live` extra).

## Licence

Apache-2.0 for the whole repository. See [LICENSE](../../LICENSE) and [NOTICE](../../NOTICE).
