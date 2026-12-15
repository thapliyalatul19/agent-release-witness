# Claude Code plugin

The plugin adds one slash command, `/release-witness`. It runs two checks from this tool on the current Claude Code session and tells you where the evidence files are. It has no hooks, changes no code and uses no network.

## Install

You need the `arw` command first:

```console
pip install agent-release-witness
```

Then add this repository as a plugin marketplace and install the plugin:

```console
claude plugin marketplace add thapliyalatul19/agent-release-witness
claude plugin install release-witness@agent-release-witness
```

You can also give the path of a local checkout instead of the GitHub name. Real output of those two commands, run against a local checkout with a scratch Claude Code configuration:

```console
Successfully added marketplace: agent-release-witness (declared in user settings)
Successfully installed plugin: release-witness@agent-release-witness (scope: user)
```

`claude plugin list` then shows:

```console
> release-witness@agent-release-witness
  Version: 0.1.1
  Scope: user
  Status: enabled
```

## Use

Inside a Claude Code session:

```console
/release-witness
```

The command finds the newest session record for the current folder and runs:

```console
arw state claims <session-file> --md .release-witness/claims.md --json .release-witness/claims.json
arw forensics survey <session-file> --md .release-witness/survey.md --json .release-witness/survey.json
```

It replies in at most 8 lines: claims checked and how many were supported, contradicted or unclassified; failed tool calls and their top causes; and the four evidence file paths. If `arw` is not installed, it says to run `pip install agent-release-witness` and stops.

## Real run (smoke run)

Run once with `claude -p "/release-witness:release-witness" --plugin-dir plugins/release-witness --model haiku` from a scratch folder (non-interactive mode names a plugin command with its plugin prefix; inside a session `/release-witness` is enough). Claude Code's reply, trimmed:

```console
The check ran on the newest transcript, but that file is probably not this session ...
- Session file: <id>.jsonl, the newest by modification time in this folder. It holds 1 run, 1 final answer, and 0 tool calls.
- Failed tool calls: 0 of 0.
- Evidence files: .release-witness/claims.md, claims.json, survey.md, survey.json
```

The four files were written. This shows the command installs, runs both `arw` steps and reports. It is a smoke run, not a finding: the folder held a tiny session.

Known limit, seen in that run: "the newest `*.jsonl` file" can be a different session than the one you are in (another window in the same folder, or a session file not yet written). The reply flags it, but check the session id before you trust the numbers.

## Not shown

Install from a GitHub repo (only a local folder was used before the push). The reply format when many claims exist.
