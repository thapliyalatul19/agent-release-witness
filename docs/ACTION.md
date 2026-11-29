# Release gate as a GitHub Action

Runs `arw gate check` on a pull request. The gate reads the evidence files your agent checks already write and gives one decision. A `BLOCKED` or `INCOMPLETE` decision fails the step. Missing evidence never passes. Nothing leaves the runner except the `pip install`.

## Use it

```yaml
name: release-gate
on: pull_request
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: thapliyalatul19/agent-release-witness@main
        with:
          policy: release/gatewitness.yaml
```

The step also writes the result table to the job summary (`$GITHUB_STEP_SUMMARY`).

## Inputs

| input | default | meaning |
|---|---|---|
| `policy` | required | path to the policy (`.yaml` or `.json`) that names the evidence files |
| `root` | the policy's folder | base folder for relative paths in the policy |
| `wheel` | empty | path or glob of a built wheel to install; empty installs `agent-release-witness` from PyPI |
| `today` | now | decide as of this date (`YYYY-MM-DD`), for waivers that expire |
| `report-dir` | `release-gate-report` | receives `decision.json`, `decision.md`, `decision.html`, `junit.xml` |

## Output

`decision` is the verdict word (`PASS`, `BLOCKED`, ...). When the step fails it can be empty; `report-dir/decision.json` always has the `verdict`.

## Keep the reports

The action does not upload anything. To keep the reports, add a step after it:

```yaml
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: release-gate-report
          path: release-gate-report
```

## What was run

Both cases ran under [act](https://github.com/nektos/act) 0.2.98 in Docker (image `catthehacker/ubuntu:act-latest`), on a wheel built with `python -m build`. The fixtures are in `action-fixtures/`; they are the `1-clean` and `2-broken` releases from `arw gate demo`.

Clean release (job succeeds, `decision=PASS`):

```
GateWitness for refund-agent 1.4.0 (1-clean): PASS
All 6 checks pass.

  check            status      files  block  waived  noted  evidence
  ---------------  ----------  -----  -----  ------  -----  --------
  outcome          PASS            1      0       0      0  StateWitness
  permissions      PASS            1      0       0      0  GrantWitness
  mcp-upgrade      PASS            1      0       0      1  MCP CallWitness
  incident-replay  PASS            1      0       0      4  Agent Incident Forensics
  alert-silences   PASS            1      0       0      0  AIOps reliability pack
  tests            PASS            1      0       0      0  JUnit XML
  cost             SKIPPED         0      0       0      0  witness result

Exit code 0.
```

Broken release (the step fails with exit code 1; the self-test job passes because it expects that):

```
GateWitness for refund-agent 1.4.0 (2-broken): BLOCKED
6 findings block the release in 4 of 6 checks.

  check            status      files  block  waived  noted  evidence
  ---------------  ----------  -----  -----  ------  -----  --------
  outcome          BLOCKED         1      1       0      0  StateWitness
  permissions      BLOCKED         1      2       0      4  GrantWitness
  mcp-upgrade      BLOCKED         1      2       0      1  MCP CallWitness
  incident-replay  BLOCKED         1      1       0      4  Agent Incident Forensics
  alert-silences   PASS            1      0       0      0  AIOps reliability pack
  tests            PASS            1      0       0      0  JUnit XML
  cost             SKIPPED         0      0       0      0  witness result

Exit code 1.
```

The workflows in `.github/workflows/` (`release-gate.yml` on `pull_request`, `action-selftest.yml` with both cases) were run with act and on GitHub-hosted runners. On the hosted runners `action-selftest.yml` passed both cases: the clean release passed and the broken release was blocked.
