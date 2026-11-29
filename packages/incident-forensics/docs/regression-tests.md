# Export a regression test from a Pydantic AI run

An exported case fixes the model's replies and runs your current application against them. This lets you test how your tools, validators and history-processing code handle a known sequence. A useful assertion checks something the application computes, such as which queue received a ticket or which tool call IDs appear in the next request. A final free-text reply from the recording will ordinarily be the same on every replay.

## Capture one run

Use the native message history from one interaction that begins with a text user prompt. For a completed run, Pydantic AI exposes the bytes directly.

```python
from pathlib import Path

result = agent.run_sync("Route the P2 checkout incident.")
Path("history.json").write_bytes(result.all_messages_json())
```

When the call may raise, capture the messages during that one run. This example preserves the original exception after writing the available messages.

```python
from pathlib import Path
from pydantic_ai import capture_run_messages
from pydantic_ai.messages import ModelMessagesTypeAdapter

with capture_run_messages() as messages:
    try:
        result = agent.run_sync("Route the P2 checkout incident.")
    finally:
        Path("history.json").write_bytes(ModelMessagesTypeAdapter.dump_json(messages))
```

Review the input locally and substitute shareable data before exporting a case for version control. The generated fixture copies the prompt and complete native model response objects. These can include tool arguments, call IDs, model text, provider metadata, usage and identifiers. A supplied expected JSON value also goes into the fixture. Inspect `replay.json` before sharing it. The incident report's redacted `evidence.json` omits the information required for replay. [Pydantic AI message history](https://ai.pydantic.dev/message-history/) · [Testing with FunctionModel](https://ai.pydantic.dev/testing/)

## Connect your application

Provide a small function importable from your project that accepts `(model, prompt)`. Return the run result, or return a value derived from your application's execution. It can be synchronous or asynchronous. Pass the supplied model into your real agent and wire dependencies to disposable test services. For an existing agent instance, a minimal adapter can look like this:

```python
# project/replay_adapter.py
from project.routing import agent, make_local_test_dependencies

def run_case(model, prompt):
    with agent.override(model=model):
        return agent.run_sync(prompt, deps=make_local_test_dependencies())
```

`make_local_test_dependencies` represents your application's test setup. The generator does not import the adapter at export time. Pytest imports it when it runs the generated test. Local tools run their normal Python bodies, so make external service clients, file paths and database connections explicit in the adapter.

## Choose an expectation

| Option | When to use it |
| --- | --- |
| `--assertion project.checks:assert_case` | Inspect the application result, the actual requests sent to the replay model, or a test dependency. A synchronous assertion function returns normally on success and raises on failure. |
| `--expect-json 2` | Check a completed run that returns a JSON-compatible value, such as an application-computed retry count. The supplied token is parsed as JSON. |

For a custom assertion, `result` is what your adapter returned. `requests` contains a snapshot of the native messages sent at each call to the replay model. In the routing tutorial the code reads the latest tool result from the second model request and asserts that the current policy selected `on-call`. [Complete adapter and assertion](../examples/regression-tutorial/alert_app.py)

Run the exporter with one expectation, and then run pytest in an environment where the application and its adapter are importable. `arw` comes from `pip install agent-release-witness`.

```console
arw forensics export-test history.json --target project.replay_adapter:run_case --assertion project.checks:assert_case --out tests/case_priority
python -m pytest -q tests/case_priority/test_regression.py
```

The output directory must be new. Give each case its own importable directory name, such as `case_priority` or `case_retry`, so pytest can collect several generated files in one suite. Commit the entire generated directory along with your adapter and assertion. The exported test uses Pydantic AI and pytest directly. Your CI job can run it with the same pytest command.

## Interrupted runs

If the application failed when it was about to send the next model request, the history may end with that request and contain no corresponding model reply. Add `--allow-request-boundary` with a custom assertion to inspect what the current application sends at that point. A replay that reaches the boundary passes `None` as the result and includes the actual request in `requests`. If the application now finishes earlier after consuming the recorded replies, the assertion can check the returned result and its history instead. The public #161 case exercises this difference between revisions. [Issue #161 case](../examples/regression-161/README.md)

## Supported scope

- Capture one non-streaming run with a single text user prompt. An agent may make multiple model calls or issue several tool calls during that run. Text and regular tool-call model responses are supported.
- Responses are replayed in order. Your application creates the system instructions, tool results and retry feedback each time. The test checks that it consumed the replies, and the expectation you supply determines which behavior is correct. Choose an assertion on actual requests or state when a final-output check would miss the bug.
- The replay fixes the model's decisions. Use this for code paths that process those decisions. Questions about how a new prompt or a different live model would behave need an evaluation with that model.
- Multi-turn conversations, multimodal inputs, provider-specific native tools and streaming event sequences are outside this export format. Inputs missing the model replies required for a replay cannot produce a complete case.
- Generated cases and custom assertions are executable Python in the target project. Use your project's normal test environment. Dependencies only need to be installed once for offline replay.
- The exporter accepts up to 16 MiB per history and 256 model responses. Success returns exit code 0. An invalid history, expectation, or destination returns 2. Pytest supplies its usual exit codes when you run the generated test.
