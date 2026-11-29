# Rejected calls, retries and hooks: how a transcript result is classified

This is the reference for `arw forensics survey` and for the grouped findings in `arw forensics analyze` on a Claude Code session transcript. It lists every rule, so a number in a report can be traced to the rule that produced it.

## What is classified

A tool result that carries `is_error: true`. A call with no result record is not an error; it is a call with no recorded outcome. Each errored result gets one class, one short subtype from a fixed vocabulary, the hook's name when a record or the text names one, and the basis the decision rested on. The result text is read inside the classifier and thrown away: reports carry the class, the subtype, the hook name and counts, never the text. `--include-excerpts` on `survey` adds up to three redacted excerpts per class and subtype (paths, hexadecimal ids and numbers replaced, cut to 100 characters).

## Classes

| class | meaning |
| --- | --- |
| blocked by a hook | a hook stopped the call: a PreToolUse hook blocked it, or the harness reports a hook error against it |
| permission denied | the permission system or the user denied the call: a permission rule, the safety check, an auto-mode denial, or the user declining a prompt |
| harness or validation rule | the harness refused the call before the tool ran: bad arguments, an unknown tool name, a read-before-edit rule, an edit that matched nothing, a size limit, a blocked long sleep |
| user interrupt | the user interrupted the run |
| the tool's own failure | the tool ran and failed: a nonzero exit code, a timeout, a missing file, a connection error |
| unknown | no rule matched. The share is printed in every report and is never folded into another class |

## Rules, in order

The first rule that matches decides. Structure comes before text.

1. **`permissionDecision` on the result record.** The harness writes the permission decision next to the result. `decision: reject` with `source: hook` (or `reasonType: hook`) is **blocked by a hook**. Any other `reject` (a config rule, a user rule, a user rejection, a safety check) is **permission denied**, with the subtype `config`, `rule`, `user_rejected` or `safety_check`. A result that errored after a decision of `accept` (including an accept from a hook) is **the tool's own failure**: the call was allowed and then failed. This is what separates a hook that blocked a call from a hook that merely printed an error.
2. **A `hook_blocking_error` attachment for this call**, from an event other than `Stop`. In Claude Code 2.1.x these attachments are written for Stop hooks, so this rule rarely fires; it is kept for builds that write one per blocked tool call.
3. **Text patterns** (the table below), on the first 2,000 characters of the result, in the order listed. Patterns you add with `--hook-pattern REGEX` are tried before the built-in hook patterns.
4. **Unknown.**

A `hook_non_blocking_error` attachment never decides the class. It is also written for hooks that ran after a tool had already failed, and in real transcripts most calls that carry one are not blocked calls.

The hook's name comes from, in order: a `--hook-pattern` that captures a group 1, the script named in the blocking attachment's command, the label in the text (`blocked by NAME hook`, or a `<tool_use_error>` that opens with a kebab-case label and a colon), the script named in the harness wrapper (`hook error: [... script.ps1]`), and last `(unnamed: <event> on <tool>)`. A hook command that is only `command hook N` has no usable name.

| order | class | subtype | pattern |
| ---: | --- | --- | --- |
| 1 | user interrupt | user_interrupt | `Request interrupted by user\|^Interrupted: the response` |
| 2 | blocked by a hook | pre_tool_hook (names the hook) | `blocked by ([\w.\-]+) hook` |
| 3 | blocked by a hook | pre_tool_hook (names the hook by its label) | `^<tool_use_error>([a-z][a-z0-9]*(?:-[a-z0-9]+)+):\s` |
| 4 | blocked by a hook | hook_error | `hook error` |
| 5 | permission denied | permission_rule | `doesn't want to (?:proceed\|take this action)\|requires? (?:approval\|permission)\|denied by (?:your permission\|a built-in)\|Claude requested permissions\|Permission to use\|permission denied by\|The user rejected\|was rejected\|not allowed to use\|contains multiple operations\|is blocked\. This path is protected` |
| 6 | harness or validation rule | unknown_tool | `No such tool available\|Error: No such tool` |
| 7 | harness or validation rule | invalid_arguments | `InputValidationError\|malformed syntax\|<tool_use_error>.*(?:required parameter\|Invalid)` |
| 8 | harness or validation rule | read_before_edit | `File has not been read\|File (?:content\|has been modified)` |
| 9 | harness or validation rule | edit_no_match | `String to replace\|Found \d+ matches` |
| 10 | harness or validation rule | sibling_cancelled | `Sibling tool call errored` |
| 11 | harness or validation rule | size_limit | `File is too large\|exceeds maximum allowed` |
| 12 | harness or validation rule | cancelled | `<tool_use_error>Cancelled\|Streaming fallback` |
| 13 | harness or validation rule | directory_rule | `changes directory before running a version-control` |
| 14 | harness or validation rule | harness_blocked | `^<tool_use_error>(?:Blocked:\|<)` |
| 15 | the tool's own failure | tool_error | `^Exit code \d+\|timed out\|\"success\": ?false\|Error:\|Traceback\|Could not connect\|ECONNREFUSED\|Error POSTing\|Error calling tool\|is not running\|failed\|No such file\|does not exist\|not found\|^\{\|Cannot\|cannot` |

The text patterns are generic shapes of Claude Code's own messages. They name no site-specific hook. A hook that words its refusal some other way is found with `--hook-pattern`, for example `--hook-pattern "NO-GO from (\w+)"`; group 1, when present, is the name reported.

## Stop-hook blocks

A Stop-hook block is a `hook_blocking_error` attachment whose event is `Stop` (or `SubagentStop`): a hook refused to let the turn end and the agent was sent back to work. A Stop event that reports a hook error which does not block is counted only in "events that reported some hook error". The follow-up call is the next model message in the same file; its size is its plain input plus cache-read plus cache-write tokens. When several hooks block one Stop event, the follow-up is measured once.

## Retry measurement

For every errored call the survey looks at the call the same agent file makes next.

* **After the result.** The next `tool_use` that appears after the errored call's result record. This is the reaction to the error, and it is the measure in the main retry table.
* **Next in file order.** The next `tool_use` in the file, whatever its position. When a model message holds several calls, the errored call's siblings come next in the file, before the model has seen any result. The second table reports this view and counts how many next calls were siblings from the same message. It exists so the two readings can be compared: a high "close variant" share with a gap of a fraction of a second is the signature of parallel siblings, not of a retry.

The next call is the same tool or a different tool. For the same tool, its arguments are compared with the errored call's. **Identical** means the same sorted JSON. **Close variant** means not identical, with a similarity ratio of at least **0.8** (`difflib.SequenceMatcher.ratio` over the sorted JSON of the arguments, the first 2,000 characters). Anything else is **different**. **Gap** is the time from the errored call's result record to the next call's record in the main table, and from the errored call's own record in the sibling-inclusive table. Arguments are compared in memory and never written anywhere. Calls are compared inside one file; a retry in a different sub-agent file is not seen.

A chain, in `analyze`, is an errored call followed by the same tool again with the same or a close variant of its arguments, continued while each attempt errors again. Its outcome is how the last attempt ended.

A retry after a hook block is not waste. In real sessions most of the "close variant" calls that follow a hook block are the agent doing what the guard asked, so the guard has its own measure below.

## What the agent did after a hook block

For every call a hook blocked (class "blocked by a hook"), the survey reads the agent's reaction from the calls issued **after** the block's result record, so a sibling issued in the same model message is never a reaction. It takes up to **3 calls** that come within **180 seconds** of the result, and the first call that relates to the blocked call decides:

| label | rule |
| --- | --- |
| same call again | the same tool with an identical input (the sorted JSON, first 2,000 characters) |
| narrowed | the same tool and a shared target, made smaller: a path below the blocked one, fewer targets, a limit, depth or offset added (`-n`, `-First`, `--max-depth`, `limit`, a `head` pipe), a recursion flag removed (`-r`, `-Recurse`, `**`), or a shorter command that keeps the words of the blocked one |
| changed form | another tool, or another command form of the same tool, that shares a target (an equal path, or one under or over the other) or at least half of its words (Jaccard over words of 4 or more characters) with the blocked call |
| abandoned | calls followed within the window but none relates to the blocked call (the agent moved on), or no call came within the window while the record continues |
| unknown | the record ends after the block, or the record carries no times |

Each label also records whether the follow-up call itself went through, was blocked again by a hook, failed another way, or has no recorded result. **Followed the guard** counts a narrowed call or a changed form whose follow-up call was not blocked again; a changed form that is blocked again is not compliance. The report also says how many "same call again" were the very next call and how many came after one or two other calls: an agent that does a prerequisite the guard asked for and then repeats the call is complying, and those repeats usually go through. Targets are paths found in the arguments of the shell, file, search and web tools (`command`, `file_path`, `path`, `pattern`, `glob`, `url`, `notebook_path`). Arguments are compared in memory and never printed. This is a rule-based read of argument text. It does not judge intent, and a shared target can make an unrelated call look like a changed form.

## Hook runs, durations and crashes

Hook records come from the transcript, per event:

* `hook_success`, `hook_cancelled`, `hook_non_blocking_error` and `hook_blocking_error` attachments, for tool, session-start and prompt events. `hookName` is `<event>:<tool matcher>` for tool events. `command` is reduced to its script or program name (the last file name ending in `.ps1`, `.py`, `.sh`, `.mjs`, `.js`, `.cmd`, `.bat`, `.vbs` or `.exe`, else the first word). Nothing else from a command line is kept.
* `stop_hook_summary` system records, one per Stop event, with one entry per hook that ran. A null duration is a run that blocked or errored. The Stop `hook_success` attachments exist only for hooks that produced output, so Stop runs are counted from the summary and the attachments are not added.
* A record that gives a hook only as `command hook N` (a position) or no command is **unnamed**. The report gives the share of runs and of hook seconds that are unnamed and groups them as `(unnamed: <event> on <tool>)`. The position is never mapped to a name in your configuration.

A **crash** is a `hook_non_blocking_error`. Its class comes from the exit code first (126, 127 and 9009 are launch failures; 124 and a recorded timeout are timeouts), then from the first non-empty line of stderr (else stdout), then from the whole text: launch or interpreter failure (`error launching`, `could not be started`, `uv_spawn`, `not enough memory/quota/storage`, `is not recognized as`, `command not found`, `bad interpreter`), script exception (`Traceback`, `Exception`, a PowerShell `Cannot convert` or `Cannot bind`, `ParserError`, `FullyQualifiedErrorId`, an `...Error` name) and timeout. Anything else is "other". "The same error" compares the exit code, the class and the first stderr line with paths, long ids and numbers replaced, in memory; no line and no hash of it is written.

A **per-call event** is PreToolUse, PostToolUse or PostToolUseFailure. A hook is reported slow when its median over those events is above `--hook-median-s`. Per-call medians are given per record (a call with two hooks counts twice) and per call (the summed time of a call's pre-tool hooks, and the slowest). When the summed time of a call's pre-tool hooks exceeds the call's own time the hooks ran in parallel and a call pays the slowest one; the report counts how often that happens. Tool seconds are call-to-result times and include the pre-tool hooks and any permission wait.

**Durations are raw.** This tool removes no quiet time (laptop sleep, idle). A cancelled hook is shown with the time it lost; a call longer than an hour is counted apart from the tool-second total. The `costwitness` package has an estate-wide quiet-time rule for call durations.

## Dead matchers and hooks that never ran

`--hooks-config FILE` reads the hooks block of a settings file (or the whole settings file). For each configured hook it keeps the event, the matcher and the command's program or script name. A tool-event matcher (PreToolUse, PostToolUse, PostToolUseFailure, PermissionRequest) is **dead** when it names no tool that any scanned session was offered (request tool list or deferred-tools list) or called. An empty matcher or `*` matches every tool; a list joined by `|` is exact names; anything else is a regular expression matched against the whole name. Matchers on other events (session start, compaction, notification) are not tool names and are never flagged. A configured hook is reported as having no recorded run when no run record names its script for that event; when runs recorded by position exist for the event the report says the hook could be among them. The configuration is today's file; the sessions are the window's.

## Sessions, sub-agents and repeated ids

A sub-agent file (`<session-id>/subagents/*.jsonl`) is attributed to its parent session by the folder name in its path, and counted as sub-agent work in the main-versus-sub-agent split. A tool-use id that already appeared in an earlier file (a resumed session can copy history) is counted once, in the first file read. A call is in a window when its own timestamp is: sessions that began earlier still count for their calls inside the window. A call whose retry would fall after the window is reported as having no next call.

## Calls to a tool that was never offered

A call is checked against the session's own tool list when its file carries the request's tool list, or, for an `mcp__` tool, a deferred-tools list. Other calls are not counted either way, and the report says how many files carry no list.
