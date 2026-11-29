# Reproduce Pydantic AI issue 161

A model returned two structured-result calls in the same turn. The first call misspelled a required field. On the affected revision the SDK replied only to that first call, so its next model request had no reply for `call_2`. PR 184 changed how multiple result tools are handled. The public issue and its fix predate this project. [Issue 161](https://github.com/pydantic/pydantic-ai/issues/161) · [PR 184](https://github.com/pydantic/pydantic-ai/pull/184)

## Repeat the comparison

You need git, network access to GitHub and to a Python package index, and Python 3.12 or 3.13 (the 2024 SDK dependencies in `requirements.txt` have no build for newer versions). Run it from a clone of this repository. The script finds the incident-forensics source in the clone, so the package does not need to be installed:

```console
python packages/incident-forensics/examples/regression-161/verify.py
```

Add `--python PATH` to choose the interpreter that makes the temporary environment. Add `--evidence result.json` to save the observed results to a new file. The script never overwrites an existing file.

What it does, in order:

1. Checks that git and `github.com` are reachable.
2. Makes a temporary virtual environment and installs the pinned runtime from `requirements.txt` and `hatchling==1.26.3` (the build tool the old SDK used).
3. Downloads each of the two commits in `upstream/pins.json` from `https://github.com/pydantic/pydantic-ai.git`, and checks that `git rev-parse HEAD` is exactly the pinned commit.
4. Builds the `pydantic_ai_slim` package from each commit into its own folder, and checks that every installed file is byte for byte the file in that commit.
5. Captures the historical run again with the old SDK, and checks it against `history.json` after discarding clock values.
6. Regenerates the pytest file and the fixture with `arw forensics export-test`, and checks that they equal the files in `generated/`.
7. Runs pytest twice, each in its own process. The Python audit hook rejects external IP connections and external DNS lookups. It allows local loopback sockets. No hosted inference, API key or database is used.

Everything is deleted when it finishes. Nothing is installed into your own environment.

| Historical revision | Required observation |
| --- | --- |
| Parent `e993c2d8d5eaf358a01bad4094ec010c4d7cd176` | One generated test fails with `Missing tool replies: ['call_2']` and pytest exit 1. |
| Fix `70105cbfff3733e04574c2af51ed6a9d9883c994` | The same test passes with pytest exit 0. |

| Exit code | Meaning |
| ---: | --- |
| 0 | Both observations matched. |
| 2 | The check ran and something did not match: a downloaded commit, a file, a regenerated test or a test result. |
| 3 | The check could not run: git is missing, GitHub or the package index cannot be reached, or a build could not be installed. The message says which. |

An unrelated test failure or an installation error never counts as a pass. [verification.json](verification.json) holds the hashes and results from one real run of this script.

## What was captured

The original report gives Python snippets and an API error. `capture_case.py` rebuilds the single model response from the report's input values and runs the real pre-fix SDK with a local `FunctionModel`. The old SDK supplies the validation failure and the incomplete retry request saved in `history.json`. Capture stops at that outgoing request. This case tests the message sequence that caused the HTTP 400. It does not call the provider, and it does not replay an original production export.

On the fixed revision the second result is valid, so the run can finish without another model turn. The assertion inspects either the next outbound request or the completed result history, then checks for exactly one reply per original tool-call ID. The generated model feeds the recorded response to real application code in both runs. See `issue161_case.py`, `generated/test_regression.py` and `generated/replay.json`.

To generate the files into a new directory yourself, run this from this folder:

```console
arw forensics export-test history.json --target issue161_case:run_case --assertion issue161_case:assert_case --allow-request-boundary --out case-161-generated
```

## Upstream source and licence

No Pydantic AI code is stored in this repository. The script downloads it from the upstream repository at run time, by commit id. Pydantic AI is released by its authors under its own licence, which comes with the downloaded source. The two commits are [before](https://github.com/pydantic/pydantic-ai/commit/e993c2d8d5eaf358a01bad4094ec010c4d7cd176) and [after](https://github.com/pydantic/pydantic-ai/commit/70105cbfff3733e04574c2af51ed6a9d9883c994).

`upstream/pins.json` names the repository, the package folder, the two commit ids and the number of package files expected from each (21). Its `archive_sha256` values are the digests of the GitHub source archives of those commits when they were recorded. The script does not check them, because GitHub does not promise that archive bytes stay the same. The commit id is the binding check.
