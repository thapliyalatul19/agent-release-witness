---
description: Check this session's final claims and failed tool calls with Agent Release Witness
allowed-tools: Bash(arw:*), Bash(ls:*), Bash(pwd), Bash(mkdir:*)
---

Run Agent Release Witness on the current Claude Code session. Read-only: change no code, install nothing, use no network.

1. Run `arw --help`. If the command is not found, tell the user to run `pip install agent-release-witness`, then stop. Do nothing else.
2. Find this session's record. Sessions live in `~/.claude/projects/<folder>/`, where `<folder>` is the current working directory with every character that is not a letter or digit replaced by `-`. Take the newest `*.jsonl` file in that folder (`ls -t`); that is the current session.
3. Run these two commands on that one file, writing the reports to `.release-witness/` in the working directory (create it first):
   - `arw state claims <session-file> --md .release-witness/claims.md --json .release-witness/claims.json`
   - `arw forensics survey <session-file> --md .release-witness/survey.md --json .release-witness/survey.json`
4. Reply with at most 8 lines: how many claims were checked and how many were supported, contradicted, or could not be classified; how many tool calls failed and the top causes; and the paths of the four evidence files. Quote numbers only from the tool's output. If a command fails, say what it printed and stop.
