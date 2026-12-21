# The guide: one agent, seven checks

This guide explains Agent Release Witness by following one example from start
to finish. A company runs a help-desk assistant. Employees ask it for help, and
it opens and changes tickets in the company's ticket system through a set of
ticket tools. The company wants to release version 2 of the assistant.

Each part adds one check to the release process and shows what that check makes
visible. The example grows as the story does: the ticket system from part 1 is
recorded in part 2, that recording is read again in part 3, and the results of
every part are judged together in part 7.

![The stack after part 7](img/stack-7.svg)

## The parts

| Part | Tool | What happens in the story | The question it answers |
|---|---|---|---|
| [1](01-statewitness.md) | StateWitness | The assistant says "done". Is the ticket there? | Did the system end up in the right state, and did the agent tell the truth about it? |
| [2](02-callwitness.md) | MCP CallWitness | The ticket tools make one field mandatory. | Which calls the agent already makes would stop working? |
| [3](03-grantwitness.md) | GrantWitness | The same recording, read again. | Which tools is the agent offered, which may it use, and which did it use? |
| [4](04-costwitness.md) | CostWitness | One new instruction. Everything still passes. | What does the same task now cost to run? |
| [5](05-incident-forensics.md) | Incident Forensics | Three days after release: duplicate tickets. | What happened, in what order, and which part did it? |
| [6](06-aiops-pack.md) | AIOps Pack | A second agent may now silence alerts. | Does it stay safe when a reply is lost on purpose? |
| [7](07-gatewitness.md) | GateWitness | Release day. | Do all the results together allow the release? |

## What every part contains

- **Why this exists**: the general problem, and the reasoning behind the design.
- **The problem**: what goes wrong in the story, with a drawing of the failure.
- **The old way and the new way**: the usual practice or tool next to this one.
- **The example, run for real**: files in [`helpdesk/`](helpdesk/), the exact
  commands, and the output they printed.
- **How a team puts it to work**: numbered steps, each with the role that owns it.
- **Questions a sceptical architect asks**: including "could we not do this with
  what we already have?" and what the tool cannot do.
- **Limits**, and **the stack so far**.

## How to read the examples

Everything in this guide can be rerun on a laptop with

```
pip install "agent-release-witness[live]"
```

Nothing needs a model or an API key. That is a choice, and it has a cost you
should know about:

- **The agents are scripted.** A small program plays the assistant and does the
  same thing every time, so each failure can be shown on demand. A real agent
  is less predictable, which is the reason to test it this way.
- **The traces in parts 4 and 5 are synthetic**, and the prices in part 4 are
  fictional. A real team exports traces from its own telemetry and uses its own
  price list.
- **The verdicts and the output are real.** Every example command on these
  pages was run against version 0.1.1, and the output shown is what it printed.
  Two things were not run for this guide, and the pages say so where they come
  up: the regression-test tutorial in part 5, and the live Docker mode of
  part 6.

For results from real agent runs, see
[What the recorded runs show](../../README.md#what-the-recorded-runs-show) and
[What it found on a real setup](../../README.md#what-it-found-on-a-real-setup)
in the main README. For every command, flag and file format, see each tool's
own README under [`packages/`](../../packages/).
