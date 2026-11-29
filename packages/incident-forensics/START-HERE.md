# Start here: Agent Incident Forensics

This folder is one of the seven tools in Agent Release Witness. The full description is in [README.md](README.md). You run the tool as `arw forensics`.

## Run the new regression-test exporter

From a clone of this repository, in a Python 3.10 or newer virtual environment:

```console
cd packages/incident-forensics/examples/regression-tutorial
python -m pip install -r requirements.txt
arw forensics export-test history.json --target alert_app:run_case --assertion alert_app:assert_p2_pages_on_call --out generated
python -m pytest -q generated/test_regression.py
```

`arw` comes from `pip install agent-release-witness`. The test runs the routing code locally and checks that a priority-2 incident reaches the on-call queue. The install downloads the example's Python dependencies. Replay needs no API key. If you repeat the export, choose a new output directory.

| To do this | Open |
| --- | --- |
| Reproduce an independently reported Pydantic AI bug before and after its upstream fix | [Issue 161 reproduction](examples/regression-161/README.md) |
| Capture an incident from your agent and write a test for the corrected behaviour | [Regression test guide](docs/regression-tests.md) |
| Change the tutorial and see which behaviour the test catches | [Routing walkthrough](examples/regression-tutorial/README.md) |

## Open a worked example

Open [the ticket incident report](docs/index.html) in a browser. It shows two records after an acknowledgment was lost and the client retried. Compare it with the [client-only report](examples/ticket-incident/client-only/report.html), which leaves the write outcome unconfirmed, and the [idempotent run](examples/ticket-incident/fixed/report.html), which observes one record.

## Reproduce the result

From this folder, run the tool on the supplied trace. It writes fresh HTML and JSON to a new directory named `case-review`.

```console
arw forensics analyze examples/ticket-incident/duplicate.otlp.json --mapping examples/ticket-incident/mapping.json --out case-review
```

## Files

| Location | Contents |
| --- | --- |
| [README.md](README.md) | What the tool answers, trace export and mapping instructions, evidence requirements and limits |
| [examples/ticket-incident](examples/ticket-incident/) | Three demo inputs, the receipt mapping, and matching HTML and JSON reports |
| [docs](docs/) | The ticket report, and redacted reports from two independently published traces |
| [examples/public-evidence](examples/public-evidence/) | Machine-readable findings from the Microsoft Agent Framework and SigNoz cases |
| [examples/upstream](examples/upstream/) | OpenTelemetry's protocol fixture, with its provenance and licence |
| [src](src/), [tests](tests/), [scripts](scripts/) | Source, tests and a script that fetches public traces |
| [LICENSE](../../LICENSE) | Licence for the whole repository |
