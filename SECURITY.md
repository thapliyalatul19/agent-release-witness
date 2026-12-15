# Security

## What the tools read and write

- Every tool reads local files and writes local files. None of them sends data anywhere.
- `arw demo` opens no network connection. A test fails the build if it tries.
- `arw state run` starts the agent command you give it. That command does whatever your agent does. Point it at a test system, never at production data.
- `arw state tap` and `arw grant tap` sit in front of an MCP stdio server and record tool calls, with their arguments and results, to a local log. Treat that log like the data the tools handle. `--redact` on the grant audit shows argument types, never values.

## Traces can hold private data

A raw trace export from an agent product can carry an account email, account ids and host details. Do not publish raw exports. The evidence in this repository was cleaned by `tools/build_demo_evidence.py`, which replaces ids and stops if a private string is left.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting: open the repository's **Security** tab, choose **Report a vulnerability**, and describe the problem there. Only the maintainer can read it. Please do not open a public issue for a security problem.

Include the command you ran and the version (`arw --version`). A problem that holds no sensitive detail can be a normal issue.

## How releases are published

Releases reach PyPI from a GitHub Actions workflow (`.github/workflows/release.yml`) that uses PyPI Trusted Publishing. No PyPI password or upload token is needed, and none is kept in the repository or in GitHub secrets. The upload job runs only in the `pypi` environment, which needs the maintainer's approval and accepts only `v*` tags. Each release's files carry a PyPI attestation that names the workflow run that built them. The steps are in `RELEASING.md`.
