# Security

## What the tools read and write

- Every tool reads local files and writes local files. None of them sends data anywhere.
- `arw demo` opens no network connection. A test fails the build if it tries.
- `arw state run` starts the agent command you give it. That command does whatever your agent does. Point it at a test system, never at production data.
- `arw state tap` and `arw grant tap` sit in front of an MCP stdio server and record tool calls, with their arguments and results, to a local log. Treat that log like the data the tools handle. `--redact` on the grant audit shows argument types, never values.

## Traces can hold private data

A raw trace export from an agent product can carry an account email, account ids and host details. Do not publish raw exports. The evidence in this repository was cleaned by `tools/build_demo_evidence.py`, which replaces ids and stops if a private string is left.

## Reporting a problem

Open a private security advisory on the GitHub repository, or an issue if the problem holds no sensitive detail. Please include the command you ran and the version (`arw --version`).
