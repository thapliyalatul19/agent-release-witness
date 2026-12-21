# One help desk. Seven checks. One release decision.

An employee asks an AI assistant to open a ticket for a broken laptop.

**The assistant replies: "Done. Ticket 5003 is open."**

Would you trust that answer?

What if the ticket was never created? What if it was created twice? What if the
assistant changed another employee's ticket, used a permission it should never
have had, or tripled the cost of handling the request?

This guide follows a fictional help-desk team as it gets its assistant ready
for release. Each part takes one of those problems, shows it with an example
you can run, and adds one check to the release process. Read the whole story,
or start with the problem that matters most to your team.

## The parts

| Part | Tool | What happens in the story | The question it answers |
|---|---|---|---|
| [1](01-statewitness.md) | [StateWitness](01-statewitness.md) | The assistant says "done". Is the ticket there? | Did the system end up in the right state, and did the agent tell the truth about it? |
| [2](02-callwitness.md) | [MCP CallWitness](02-callwitness.md) | The ticket tools make one field mandatory. | Which calls the agent already makes would stop working? |
| [3](03-grantwitness.md) | [GrantWitness](03-grantwitness.md) | The same recording, read again. | Which tools is the agent offered, which may it use, and which did it use? |
| [4](04-costwitness.md) | [CostWitness](04-costwitness.md) | One new instruction. Everything still passes. | What does the same task now cost to run? |
| [5](05-incident-forensics.md) | [Incident Forensics](05-incident-forensics.md) | Three days after release: duplicate tickets. | What happened, in what order, and which part did it? |
| [6](06-aiops-pack.md) | [AIOps Pack](06-aiops-pack.md) | A second agent may now silence alerts. | Does it stay safe when a reply is lost on purpose? |
| [7](07-gatewitness.md) | [GateWitness](07-gatewitness.md) | The next release is due. | Do all the results together allow it? |

## Run the examples

You need Git and Python 3.10 or newer. The examples use local files and
scripted agents. No model account and no API key are needed.

Clone the repository and install the version this guide was written against:

```
git clone https://github.com/thapliyalatul19/agent-release-witness.git
cd agent-release-witness
python -m pip install "agent-release-witness[live]==0.1.1"
```

Start each part from the repository root; each part tells you which folder to
enter. The commands create local test data and reports inside that folder.

Some examples fail on purpose. The expected verdict and exit code are shown
next to each run.

**[Start with part 1: did the ticket really get opened?](01-statewitness.md)**

## How the seven checks fit together

![The stack after part 7](img/stack-7.svg)

**The complete release process.** Each part shows this picture with one more
check filled in. You do not need to understand all seven before you start.

## What every part contains

- **Why this exists**: the general problem, and the reasoning behind the design.
- **The problem**: what goes wrong in the story, with a drawing of the failure.
- **How this compares with existing tools**: what teams can already do, and
  what this tool adds.
- **The example, run for real**: files in [`helpdesk/`](helpdesk/), the exact
  commands, and the output they printed.
- **How a team puts it to work**: numbered steps, each with the role that owns it.
- **Questions a sceptical architect asks**: including "could we not do this with
  what we already have?" and what the tool cannot do.
- **Limits**, and **the stack so far**.

## What is real and what is not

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
