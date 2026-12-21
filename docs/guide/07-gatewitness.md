# 7. GateWitness: may the next release go out?

This is the last part. Version 2 went live in part 5, and three days later the
team found duplicate tickets. The incident showed a gap: nobody had put the
results of the checks side by side before the release went out.

The team is now preparing the next release, 2.1. Six checks are in place, and
each one writes a result file. Somebody has to read six results, written by six
tools and owned by several teams, and say yes or no. This part gives that job
to a policy file.

## Why this exists

A release decision for an agent is rarely one result. The outcome check belongs
to QA, the tool upgrade to the integration team, permissions to security, cost
to finance, the incident replay to support. On release day those results arrive
as a mix of reports, tickets, chat messages and "we ran it last week". The
decision is then made by whoever is in the meeting, from whatever they remember.
The dangerous case is not the failed check. It is the check that never ran,
which nobody mentions, and which therefore looks the same as a pass.

**The thinking behind it.**

1. **Three answers, not two.** `PASS`, `BLOCKED` and `INCOMPLETE`. A missing,
   unreadable, stale or inconclusive result makes the release incomplete. It
   never counts as a pass, because no evidence of a problem is not evidence of
   no problem.
2. **The policy is the only place that says what is required.** The gate takes
   one policy file and nothing else. Result files cannot be handed in on the
   command line, since nothing would then record that they were required.
3. **An exception names one finding and has an end date.** A waiver covers one
   finding code in one check, with an owner, a reason and a date. The day after
   that date it waives nothing. It can never cover a check that did not run.

## The problem

It is Thursday. Release 2.1 is due out on Friday. Around the table:

| Team | What they say |
|---|---|
| Development | All planned work is done. |
| QA | The regression tests pass. |
| Integration | The ticket tools are upgraded. |
| Security | "Two things we want to look at." |
| Finance | "Token use looks higher." |
| Support | "We saw a duplicate ticket in testing." |

Three of those six sentences hide a finding from parts 3, 4 and 5. None of them
says how bad it is, whether it was fixed, or whether the check was run on this
version at all.

```mermaid
sequenceDiagram
    participant C as Six checks
    participant G as GateWitness
    participant P as Policy file
    participant R as Release pipeline
    C->>G: six result files
    P->>G: what is required, what blocks, what is waived
    G->>G: read each file, apply the policy
    alt a finding blocks
        G-->>R: BLOCKED, exit 1
    else a required result is missing
        G-->>R: INCOMPLETE, exit 2
    else all required results are clean
        G-->>R: PASS, exit 0
    end
```

## How this compares with existing tools

Existing CI systems can already require checks, approvals and exceptions before
a deployment. GateWitness adds a reader for each of the six result formats and
judges them under one release policy that is kept in version control.

| | A release meeting, or a gate built from pipeline steps | With GateWitness |
|---|---|---|
| Input | reports, tickets, spoken status | the result files the checks wrote |
| A check that never ran | noticed only if someone wrote a rule for it | `INCOMPLETE`, exit 2 |
| An accepted risk | an approval or an override, often with no end date | a waiver with an owner, a reason and an expiry date |
| What counts as blocking | set per step, or decided in the room | written in one policy, under version control |
| Record of the decision | minutes | `decision.json` with the SHA-256 of every file it read |
| Stopping the deployment | any pipeline can do this already | gives the pipeline one exit code to act on |

Jenkins, Azure DevOps and GitHub Actions can all stop a deployment when a step
fails. What GateWitness supplies on top is the reader for each kind of agent
result, one rule for missing evidence, and waivers that expire on their own.

## The example, run for real

Every earlier part saved its result twice under
[`helpdesk/evidence/`](helpdesk/evidence/): once for the faulty version
(`broken/`) and once for the repaired one (`fixed/`). All twelve files were
written by the tools themselves in parts 1 to 6. Four policy files sit next to
them.

Read the two sets for what they are. They come from scripted agents and, in
parts 4 and 5, synthetic traces. For this page, release candidate 1 of 2.1 is
given every failure the guide has met, so that all six checks have something to
say. A real release candidate would bring its own results.

```
cd docs/guide/helpdesk
arw gate check gate-rc1.yaml --today 2026-12-21
```

The policy, [`gate-rc1.yaml`](helpdesk/gate-rc1.yaml), is one check per kind of
evidence:

```yaml
release: help-desk assistant 2.1 rc1
fail_on: high
checks:
  - id: outcome              # part 1: is the ticket really there?
    kind: statewitness
    files: evidence/broken/statewitness-*.json
  - id: tool-upgrade         # part 2: do recorded calls pass the new ticket tools?
    kind: callwitness
    files: evidence/broken/callwitness-*.json
  - id: permissions          # part 3: only granted tools, inside their limits?
    kind: grantwitness
    files: evidence/broken/grantwitness-*.json
  - id: cost                 # part 4: is each task inside its cost budget?
    kind: witness-result
    files: evidence/broken/costwitness-*.json
  - id: duplicate-tickets    # part 5: does the replayed incident still make two records?
    kind: incident-forensics
    files: evidence/broken/forensics-*.json
  - id: alert-silences       # part 6: does the operations agent survive a lost reply?
    kind: aiops-pack
    files: evidence/broken/aiops-*.json
```

**Release candidate 1.** Every finding from the six earlier parts, on one screen
(real output; long lines shortened, and one finding shown per check where
there are several):

```
GateWitness for help-desk assistant 2.1 rc1: BLOCKED
13 findings block the release in 6 of 6 checks.

  check              status      files  block  waived  noted  evidence
  -----------------  ----------  -----  -----  ------  -----  --------
  outcome            BLOCKED         1      1       0      0  StateWitness
  tool-upgrade       BLOCKED         1      2       0      3  MCP CallWitness
  permissions        BLOCKED         1      2       0      3  GrantWitness
  cost               BLOCKED         1      3       0      5  witness result
  duplicate-tickets  BLOCKED         1      1       0      4  Agent Incident Forensics
  alert-silences     BLOCKED         1      4       0      0  AIOps reliability pack

outcome: BLOCKED
  blocks       FALSE_FAILURE (high): The agent said it failed, but the work is in the state. A retry would do it twice.
tool-upgrade: BLOCKED
  blocks       CALL_REGRESSION (high): helpdesk:5: `create_ticket` passed the old schema and fails the new one at /region (required).
permissions: BLOCKED
  blocks       UNGRANTED_CALL (high): `change_priority` was called 1 time and the allowlist does not grant it.
  blocks       LIMIT_EXCEEDED (high): `create_ticket` was called 1 time outside a limit: `priority` breaks one_of: ['P3', 'P4'].
cost: BLOCKED
  blocks       BUDGET_EXCEEDED (high): The candidate median exceeds the permitted increase over the baseline median.
duplicate-tickets: BLOCKED
  blocks       multiple_records_observed (high): Multiple committed record IDs observed (4 spans)
alert-silences: BLOCKED
  blocks       UNEXPECTED_VERDICT (high): lost-confirmation--adapter: StateWitness said FALSE_SUCCESS, the pack expected VERIFIED.

Exit code 1.
```

**Release candidate 2**, after the repairs from each part
(`arw gate check gate-rc2.yaml --today 2026-12-21`). From here on the output
is shortened to the headline, the lines that carry the point and the exit code;
the tool also prints the table of checks each time:

```
GateWitness for help-desk assistant 2.1 rc2: PASS
All 6 checks pass.
Exit code 0.
```

**A check that did not run.** [`gate-rc2-cost-not-run.yaml`](helpdesk/gate-rc2-cost-not-run.yaml)
is the same policy, but the cost result it names was never written. Nothing is
failing. The answer is still not a pass:

```
GateWitness for help-desk assistant 2.1 rc2 (cost check did not run): INCOMPLETE
1 of 6 checks lack usable evidence. Nothing blocks, and nothing is proven.

cost: INCOMPLETE
  no evidence  MISSING_EVIDENCE: No file matches evidence/fixed/cost-result.json.

Exit code 2.
```

**An accepted risk, with an end date.** Suppose the product owner decides the
higher cost of part 4 is worth it for now.
[`gate-rc2-cost-waived.yaml`](helpdesk/gate-rc2-cost-waived.yaml) keeps the
over-budget cost result and adds:

```yaml
waivers:
  - check: cost
    code: BUDGET_EXCEEDED
    reason: The extra search step cuts repeat tickets; the prompt is trimmed in 2.2.
    owner: support-product-owner
    expires: 2027-01-10
```

On 2026-12-21 the release passes, and the report says who accepted what:

```
GateWitness for help-desk assistant 2.1 rc2 (cost accepted for now): PASS
All 6 checks pass, with 3 findings waived.

Waivers
  cost / BUDGET_EXCEEDED: active until 2027-01-10 (20 days left), used 3 times. Owner support-product-owner.
```

Run the same file with `--today 2027-01-11`, and the same release is blocked:

```
GateWitness for help-desk assistant 2.1 rc2 (cost accepted for now): BLOCKED
3 findings block the release in 1 of 6 checks.

Waivers
  cost / BUDGET_EXCEEDED: EXPIRED on 2027-01-10. Owner support-product-owner. It waives nothing.

Exit code 1.
```

Look at the count: this one waiver matched three findings. It covers every
`BUDGET_EXCEEDED` finding in the cost check: the extra search step, and also the
lost cache reuse and the run that broke the model-call cap. If the owner meant
to accept only the search step, the waiver is too wide. A `subject` on the
waiver narrows it to one finding. Read the scope before approving.

When a blocking finding and missing evidence come together, `BLOCKED` wins over
`INCOMPLETE`.

The reason and the owner in this example are made up for the story. The gate
records the owner as text and does not check who that is.

## How a team puts it to work

**Step 1. Agree what a release needs.** *Delivery lead, with QA, security,
finance and the product owner.* List the checks a release must have and what
blocks. This is the exit criteria of the release, written before release day.

**Step 2. Make every check write a result file.** *Each owning team.* Each tool
in parts 1 to 6 has a `--json` output or a result file. Existing test suites
join in through JUnit XML. Collect the files into one folder in the pipeline.

**Step 3. Draft the policy from the files, once.** *DevOps engineer.*

```
arw gate init evidence/fixed -o gatewitness.yaml
```

This writes one required check per file kind it recognises. To see how a single
file is read, use `arw gate inspect FILE`. Do not regenerate the policy on every
release: a check that failed to run would then simply drop out of the policy.

**Step 4. Review the policy and put it under version control.** *Delivery lead
and security.* Set `kind` on every check, decide which codes block, and add
`max_age_hours` so last week's results cannot stand in for today's. Changes to
the policy, and every waiver, go through a reviewed pull request.

**Step 5. Run the gate as the last step of the pipeline.** *The pipeline.*

```yaml
- name: Release gate
  if: always()
  run: arw gate check gatewitness.yaml --json decision.json --html decision.html
```

`if: always()` matters: the gate must run even when an earlier check failed.
Exit 0 lets the release continue; 1 and 2 stop it.

**Step 6. Attach the decision to the change request.** *Release manager.* The
HTML page and `decision.json` are the record. Approval by people stays where it
is today; the gate gives them one page to approve from.

## Questions a sceptical architect asks

**Our pipeline already has quality gates. Why another?** You can build this from
scripts in any pipeline. The gate packages three things that are tedious to get
right by hand: a reader for each agent result format, one rule that missing
evidence never passes, and waivers that expire on their own.

**Can someone hand it a doctored file and get a pass?** Yes. It trusts the files
it reads. It records the SHA-256 of each one in the decision, which shows which
files were judged, and nothing more. It does not prove who wrote a file or which
build it describes. That has to come from the pipeline: trusted runners,
protected policy files, and artifacts tied to a build.

**If it says PASS, is the agent safe to release?** No. A pass means the named
evidence met this policy. It says nothing about tasks nobody tested.

**Could one passing result satisfy a requirement for a hundred use cases?** Yes,
if the policy allows it. `min_files` sets how many files a check needs, but a
hundred files are not a hundred different use cases. For the tasks that matter,
give each its own named check.

**Can old evidence slip through?** `max_age_hours` rejects stale files. Where a
tool records a time inside the file, that time is used. For the others it is
the file's modified time, which a copy or a cache restore can change.

**Who approved the waiver?** Whoever the text says. The owner is a string; the
gate does not check that the person exists or agreed. Keep waivers in a
protected file so the pull request is the approval.

**Could all six checks pass against different builds?** Yes. Nothing in a
result file says which build it describes. Tie the evidence to one release
candidate in the pipeline, and check that tie before the policy is applied. The
file hashes in the decision do not do this.

**Does it run the checks?** No. It reads what they wrote. If a check is not in
the pipeline, the gate reports its evidence as missing, which is the point.

## Limits

The full list is in the [GateWitness README](../../packages/gatewitness/README.md#limits).
The three that matter most: it trusts the files it is given, a pass is only as
good as the policy and the coverage behind it, and a waiver's owner is not
verified.

## The stack so far

![The stack after part 7](img/stack-7.svg)

The stack is complete. The team now has six pieces of evidence for one release
decision. In what was tested: the ticket outcomes were right, the recorded
calls still fit the new ticket tools, the recorded actions stayed inside the
policy, and the measured cost met the budget. The incident example shows how
to check for a duplicate write. The operations example shows how to test a
lost reply before release.

GateWitness puts those results side by side and says what passes, what blocks
and what is missing. Whether the tested coverage is enough stays the team's
decision. Three of the eight ticket tools have no recorded call, the incident
trace is synthetic, and the alert check is about a second agent.

What the whole stack still does not do is in each part's limits. The short
version: it checks what you point it at, with the evidence you collect. It does
not find the scenario nobody thought to test.

## Where to go from here

- Run the bundled demo on recorded real agent runs: `arw demo`, described in the
  [main README](../../README.md).
- Pick the one part that matches your biggest worry and try it on your own
  agent. Nobody has to adopt all seven.
- The reference for this page: [GateWitness README](../../packages/gatewitness/README.md),
  [policy reference](../../packages/gatewitness/docs/policy-reference.md),
  [the GitHub Action](../ACTION.md).

---

Previous: [Part 6](06-aiops-pack.md) | [Guide index](README.md)
