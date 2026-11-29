# Replay a priority-routing decision

The recorded model asked the application to route a priority-2 incident. In the bundled history, an earlier version of the routing tool returned `backlog`. The model then replied "Routing complete." The corrected tool sends the same incident to `on-call`. This local teaching example uses synthetic data and runs without credentials.

From a clone of this repository, in a Python 3.10+ virtual environment where `pip install agent-release-witness` has been run (it gives the `arw` command), run:

```console
cd packages/incident-forensics/examples/regression-tutorial
python -m pip install -r requirements.txt
arw forensics export-test history.json --target alert_app:run_case --assertion alert_app:assert_p2_pages_on_call --out generated
python -m pytest -q generated/test_regression.py
```

The generated test supplies the recorded model responses and executes the routing tool in `alert_app.py`. Its assertion looks at the tool result the live application sends back to the model. To see the test catch the regression, change `priority <= 2` to `priority < 2` in `queue_for` and rerun the last command. Change it back to restore the pass. Use a fresh output directory if you export again.

## Capture provenance

`history.json` was captured with the version in `requirements.txt`, using the native `result.all_messages_json()` serializer. To regenerate a new capture, run:

```console
python capture_example.py fresh-history.json
```

The capture script runs the earlier faulty policy, with a local model returning two fixed replies. Its IDs and timestamps may differ on each run. The recorded tool result, prompt and model replies are visible in the JSON.

## Adapt the example

Supply the message history from a single run, write a test adapter that accepts the supplied model and prompt, and point `--target` at that adapter. Replace external services in the adapter with local test doubles or disposable test data. A tool called by your agent runs its normal Python body. Choose a specific outcome for your assertion, such as the queue assigned or a row actually committed to a test database. Assertions can inspect the application result and the requests received by the replay model.
