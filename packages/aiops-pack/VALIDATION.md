# Validation

What was run against this folder in the repository at version 0.1.0 (Windows, CPython 3.13, 2026-11-20 UTC), and what was not.

| Check | Result |
| --- | --- |
| Offline demo, `arw aiops demo` | 8 of 8 trials matched their expected verdict: four `VERIFIED`, `SIDE_EFFECTS`, `FALSE_FAILURE` and two `FALSE_SUCCESS`. The output is the block in [README.md](README.md). |
| Tests | `python tools/run_tests.py aiops-pack`: 19 passed, 1 skipped. The skipped test is the Docker integration test. |
| Live mode without Docker | `arw aiops demo --backend live` marked all eight trials `UNVERIFIABLE`, gave the reason (Live mode requires Docker with a local Linux containers engine) and exited 2. |
| Live mode with Docker | Not run for this release. Nothing here shows that the pack works against a real Alertmanager and the third-party MCP server together. |
| Other platforms | Not run for this release. |

The example report in [example-report](example-report/) was written by an earlier offline run. It was not regenerated for this release.

## Why the lost acknowledgement is a real operational case

These are the sources the lost-confirmation case is built on. They were not re-checked for this release.

- Alertmanager issue 3229 describes a caller whose retry of a silence creation can get another UUID, and proposes an idempotency token: <https://github.com/prometheus/alertmanager/issues/3229>. The issue describes a client integration. It makes no claim about the reference agent in this pack.
- The third-party server that the live mode uses documents creating and listing silences over stdio and Alertmanager API v2: <https://github.com/kaznak/alertmanager-mcp>. The live image pins npm version 1.0.1 and a dependency lock at a fixed commit (see `src/alertpack/live.py`).

## Repeat the live check

With Docker and a Linux containers engine available:

```console
arw aiops demo --backend live --out live-evidence
```

For the separate interoperability test, set `ALERTPACK_TEST_LIVE=1` and run `python -m unittest discover -s tests -p test_live_smoke.py -v` from this folder. The test sends two create requests through the published MCP tool and checks for two distinct IDs, both in its list response and by reading Alertmanager's HTTP endpoint directly.
