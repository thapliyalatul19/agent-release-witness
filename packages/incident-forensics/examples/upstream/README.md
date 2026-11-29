# Independent protocol fixture

`otel-proto-trace.json` contains the field values from [OpenTelemetry's trace request example](https://github.com/open-telemetry/opentelemetry-proto/blob/main/examples/trace.json). Only JSON whitespace has been normalized. The file is distributed under [Apache License 2.0](LICENSE-Apache-2.0.txt). Attribution belongs to the OpenTelemetry Authors.

The file contains one SERVER span lasting exactly one second. Its parent ID refers to a span outside the export. An analyzer should preserve the reference and report that gap. This fixture exercises format compatibility on upstream data.

To compare a fresh copy with the bundled data, download `examples/trace.json` from the [upstream repository](https://github.com/open-telemetry/opentelemetry-proto), then run this Python snippet with its path. The expected SHA-256 digest is `da1ba12f5786bf7b0d37a6cb00821820158f63bc71b37c36389f9b633dbd8cdd`. A format-preserving upstream edit changes the digest only if a field, value or array changes.

```console
python -c "import hashlib,json,sys; b=json.dumps(json.load(open(sys.argv[1],encoding='utf-8')),sort_keys=True,separators=(',',':'),ensure_ascii=False).encode(); print(hashlib.sha256(b).hexdigest())" trace.json
```
