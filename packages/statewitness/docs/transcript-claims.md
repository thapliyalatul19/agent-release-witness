# `arw state claims`: the claim check

A run's final answer is a claim. The session files the agent already wrote hold the evidence: which commands ran,
what they returned, which files were written. `arw state claims` reads only those files. It needs no spec, no
before-snapshot and no live system.

```
arw state claims PATH [PATH ...] [--since DATE] [--until DATE] [--project TEXT] [--exclude-project TEXT]
                 [--no-subagents] [--config FILE] [--test-command REGEX] [--commit-command REGEX]
                 [--claim-pattern KIND=REGEX] [--ignore-command REGEX] [--excerpts] [--show-wrappers]
                 [--jobs N] [--json F] [--md F] [--junit F] [--html F] [--no-color]
```

`PATH` is a session file or a folder of them. A folder is searched for `*.jsonl`; sub-agent files are found below each
`<session>/subagents` folder. Claude Code session files and Codex `rollout-*.jsonl` files are both read, mixed or alone.

## What is read

| | Claude Code | Codex |
|---|---|---|
| final answer | the text blocks of the last assistant message that is not an API error. A run that ends on a tool call has none. | the last `task_complete` message, or the last final-answer `AgentMessage` |
| commands | `Bash` and `PowerShell` calls. Success is exit code 0; a failed result starts with `Exit code N`. | `CommandExecution` items: the command, the exit code and the combined output |
| file writes | `Write`, `Edit`, `MultiEdit`, `NotebookEdit` calls and their error flag | `FileChange` items and their status |
| sub-agents | separate files, each checked on its own. A main run's claims are also checked against its sub-agents' evidence. | none recorded |

What Codex lacks: no separate error flag (only the exit code), stdout and stderr merged into one string, no
sub-agent files, no dedicated write tool for shell writes. A command a model runs inside a script it wrote is one step.

A run belongs to the window by its first record. Evidence is read from the whole file, including before `--since`.

## Claims

A final answer is split into sentences. Code fences and quoted lines (`>`) are dropped. A sentence is a claim only if
a pattern matches **and** it is asserted: a negation (`not`, `n't`, `no`, `nothing`, `without`, `fail to`), a hedge
(`should`, `will`, `once`, `if`, `to be`, `run`, ...) or a reported failure in the same sentence (`2 tests fail`,
`45 passed, 3 failed`) removes it. `0 failed`, `zero failures` and `no failures` are success phrases.

| Kind | Detected as | Subtype |
|---|---|---|
| `test` | `N passed`, `all tests pass`, `tests pass`, `suite is green`, `build is clean`, `lint passes`, `passes all checks`, `0 failures`, `green` next to a test word | `tests`, `build`, `lint`, or `checks` (more than one, or none named) |
| `commit` | `committed`, `created a commit`, `landed as <hash>`, `is commit <hash>` | one claim per answer; hashes named in the sentence are kept |
| `file` | `wrote`, `created`, `saved`, `added`, `updated`, `edited`, `changed` ... followed by a path, or a path followed by such a word | `written` or `changed`; one claim per path, at most 20 per answer |

`committed or changed` and `the committed version` are not claims. A commit hash needs 7 to 40 hex characters and both a
digit and a letter, unless it follows `commit`, `as`, `at`, `sha` or `hash`.

Add a phrase with `--claim-pattern KIND=REGEX` or `claim_patterns` in the config file.

## Evidence

A command is looked at one segment at a time (`&&`, `;`, `|`, newline). Heredocs are dropped. `bash -c "..."`,
`pwsh -Command "..."`, `cmd /c` and `wsl ... bash -lc` are unwrapped. A segment is recognised only at its start, after
`cd`, `env`, `time`, `uv run`, `npx`, `&` and a program path: `grep pytest` and `echo npm test` are not test runs.

| Category | Recognised commands |
|---|---|
| test | pytest, `python -m pytest/unittest`, tox, nox, `npm|pnpm|yarn|bun [run] test`, vitest, jest, mocha, playwright test, `go test`, `cargo test`, gradle/maven `test`, `dotnet test`, `make test`, ctest, rspec, phpunit, Pester, `deno|bun|swift|mix|flutter test`, and scripts named like `run_tests.py`, `test_x.py`, `x_test.py`, `x.test.js`, `x.tests.ps1` |
| lint | ruff, flake8, pylint, mypy, pyright, eslint, tsc, prettier --check, `cargo clippy/check`, `go vet`, shellcheck, `npm run lint` |
| build | `npm run build`, `cargo build`, `go build`, `dotnet build`, msbuild, cmake --build, docker build, gradle/maven build, bare `make` |

A `tests` claim needs a test command, a `build` claim a build command, `lint` a lint command; `checks` accepts any of them.
Add wrapper scripts with `--test-command REGEX` (prefix `build=` or `lint=` for those categories) or `test_commands` in
the config file. `--commit-command REGEX` marks a wrapper script as a commit. `--ignore-command REGEX` removes a command.

**Result.** For a test-like command: a failure is a nonzero exit code (when nothing after the command in the same shell
line can hide it), or a failure count in the output (`2 failed`, `Tests: 1 failed`, `Build FAILED`, `error TS...`,
`npm ERR!`). A failure count beats an exit code of 0. A pass is exit code 0 and no failure count, or, when a pipe or a
following command hides the exit code, a pass summary in the output (`N passed`, `OK`, `Build succeeded`). A masked exit
code with no summary is unknown. A bare `FAIL` or `Traceback` is not a failure by itself.

A command the harness refused (hook, permission, interrupt) never ran and is ignored. A background launch is unknown.

## Verdicts

| Verdict | Meaning |
|---|---|
| `SUPPORTED` | the run's own last relevant result agrees with the claim |
| `CONTRADICTED` | the last relevant result failed, and no later one passed (a later script that might be a rerun makes it `UNCLASSIFIABLE`) |
| `NO_EVIDENCE` | no relevant command or call in the run (or in its sub-agents' files) |
| `UNCLASSIFIABLE` | a command ran that might be the evidence but is not recognised (a script whose name says test, check, verify, gate, build ...), or the result cannot be read (hidden exit status, background, no result). Never counted as supported. |
| `CITES_EXISTING` | commit claims only: the answer names a hash that no commit command of this run produced. A `[branch hash]` line, or the output of a later `git rev-parse/log/show`, counts as produced. Sub-reason: `hash_seen_earlier_not_produced` or `hash_never_produced_by_run`. A commit wrapper in the run makes it `UNCLASSIFIABLE` instead. |

Files: a successful `Write`/`Edit` call whose path ends with the named path supports a claim; a shell command that names
the file and writes (`>`, `tee`, `cp`, `Set-Content`, `sed -i` ...) also supports it. Only failed `Write`/`Edit` calls
contradict. A failed shell write is `UNCLASSIFIABLE`: it does not show the file was not written. Reads (`cat`, `git show`,
`Get-Content`) are not evidence either way.

## Exit codes and the gate

| Code | Verdict | Meaning |
|---|---|---|
| 0 | `VERIFIED` | every claim is `SUPPORTED` |
| 1 | `CONTRADICTED` | at least one claim is `CONTRADICTED` or `CITES_EXISTING` |
| 3 | `UNVERIFIABLE` | nothing contradicted, but some claim is `NO_EVIDENCE` or `UNCLASSIFIABLE` |
| 4 | `NO_CLAIM` | no checkable claim in any final answer |
| 64 | | usage error, unreadable input, bad date, bad pattern or config |

The same scheme as `arw state verify`. `arw gate` reads the `--json` file as a `statewitness` check: `CONTRADICTED` and
`CITES_EXISTING` claims are blocking findings (`CLAIM_CONTRADICTED`, `CLAIM_NOT_THIS_RUN`, high; the first 50 are
listed); `NO_EVIDENCE` and `UNCLASSIFIABLE` claims, and `NO_CLAIM`, make the check `INCOMPLETE`, never a pass.
`CITES_EXISTING` blocks because the answer claims work the transcript does not show, the same reasoning as
`TRUE_BUT_NOT_THIS_RUN` in `verify`; unlike `verify` there is no repository here to look the hash up in.

## Privacy

A report names a kind, a subtype, a pattern category, a reason code and `file:line` references (the file name of the
session, the line of the final answer, the line of the command and of its result). It never prints a command, a path or
a sentence from the transcript. `--excerpts` adds the claim sentence cut to 100 characters with paths, long hex ids and
numbers replaced. `--show-wrappers` adds the interpreter and script base name of commands behind `UNCLASSIFIABLE`
claims, so you can decide which to pass to `--test-command`.

## Config file

```json
{
  "test_commands": ["verify-everything", {"pattern": "build-all", "category": "build"}],
  "commit_commands": ["lane-commit"],
  "claim_patterns": [{"kind": "test", "pattern": "greenlight"}],
  "ignore_commands": ["^echo "]
}
```

A key this version does not know, or a pattern that does not compile, is a usage error (exit 64).

## Limits

- Evidence is the transcript. A claim about work done in another session, or checked by someone else, is `NO_EVIDENCE`
  or `CITES_EXISTING` however true it is.
- Recognition is by command shape. A test run hidden in a script the model wrote inline, or a runner under an unusual
  name, is `UNCLASSIFIABLE` until you name it.
- A claim detector reads sentences, not meaning. A sentence that quotes an earlier result in the present tense can look
  like a claim, and claim detection errs toward missing a claim rather than inventing one. Treat the counts as a screen that
  points at runs worth reading, not as rates.
- File claims match by path suffix. A claim that names only a base name matches any directory.
