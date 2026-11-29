# Research and naming

Checked **2026-11-17** against the primary sources below. These are documentation
comparisons, not independent benchmarks or audits of the other tools.

## Name checks

The brief proposed `costwitness`. Its PyPI JSON endpoint returned HTTP 404 and a
GitHub repository-name search returned zero results. However, an existing
software product already uses [Costwitness](https://costwitness.com/) for
construction-contract cost tracking. This project therefore uses
**AgentCostWitness**, package and command `agentcostwitness`.

The following public registry requests were made directly:

| Request | Observed result |
| --- | --- |
| [PyPI: costwitness](https://pypi.org/pypi/costwitness/json) | HTTP 404 |
| [GitHub name search: costwitness](https://api.github.com/search/repositories?q=costwitness+in:name) | HTTP 200; `total_count: 0` |
| [PyPI: agentcostwitness](https://pypi.org/pypi/agentcostwitness/json) | HTTP 404 |
| [GitHub name search: agentcostwitness](https://api.github.com/search/repositories?q=agentcostwitness+in:name) | HTTP 200; `total_count: 0` |

These results mean no matching published package or public repository was found
at the time checked. They do not reserve a name, guarantee registration, or
establish trademark clearance. The intended repository is
`thapliyalatul19/agent-release-witness` (folder `packages/costwitness`).

## Existing tools

| Tool | What its documentation describes | AgentCostWitness's intended fit |
| --- | --- | --- |
| [LiteLLM budgets](https://docs.litellm.ai/docs/proxy/users) | Gateway budgets for keys, users, teams, models, and agents; live spend enforcement and request budget reservation. | Compare already recorded runs between releases. AgentCostWitness does not intercept or stop live requests. |
| [Langfuse cost tracking](https://langfuse.com/docs/observability/features/token-and-cost-tracking) | Per-generation usage and cost; supplied costs or prices inferred from model definitions; custom prices, dashboards, alerts, and metrics. | Produce a portable local comparison and release verdict from exported files and one owner-controlled price file. |
| [Phoenix cost tracking](https://arize.com/docs/phoenix/tracing/how-to-tracing/cost-tracking) | Token-based LLM costs, cache details, custom prices, and aggregation to traces, sessions, experiments, and projects. | Match tasks across two local exports without running an observability service. |
| [ezop-agentcost](https://pypi.org/project/ezop-agentcost/) | A direct alternative: base/head fixture runs behind a recording proxy, repeated-sample comparisons, bootstrap intervals, segment/cache/model-price attribution, a `diff` command, and CI integration. | Analyze existing OpenTelemetry exports without rerunning the agent, configuring a proxy, collecting prompt payloads, or supplying API keys. Counts-only traces support less detailed attribution than captured prompt segments. |

The publisher's PyPI page links ezop-agentcost to
[ezop-ai/ezop](https://github.com/ezop-ai/ezop/tree/main/agentcost). The PyPI
description was read; its repository source and runtime were not audited in this
comparison.

There is no claim that cost regression detection, offline cost analysis, or
cost attribution is new. AgentCostWitness's scope is a small file-based workflow
that produces a versioned result for the Witness portfolio's release gate.

## Interpretation boundaries

- Use the same price file for both cohorts to isolate usage and model-mix
  changes from price-list updates. These calculations estimate covered token
  charges; they are not an invoice reconciliation.
- More calls, larger inputs per call, lower cache-hit ratios, model changes,
  explicit retries, and repeated tools are observable signals. Correlation
  does not prove which code change caused a regression. Signals can overlap;
  do not add them as independent dollar contributions.
- A repeated tool name alone does not prove a harmful loop. Missing retry
  instrumentation does not prove that no retries occurred.
- Medians and spread describe observed samples. They do not establish a
  confidence level or guarantee that future runs stay within budget.
- Unknown prices or missing usage must remain unknown. Report available tokens
  and counts; never make an unpriced call appear free.
- Match task IDs before comparison. Unmatched work is incomplete coverage, not
  a contribution to a cross-task average.
- Token prices do not capture every possible charge. Tool billing, hosted
  execution, provider-specific fees, and unsupported modalities need separate
  accounting.

## Primary references

- [OpenTelemetry GenAI span conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/)
- [OpenTelemetry GenAI attribute registry](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/)
- [LiteLLM budgets and rate limits](https://docs.litellm.ai/docs/proxy/users)
- [Langfuse model usage and cost tracking](https://langfuse.com/docs/observability/features/token-and-cost-tracking)
- [Phoenix cost tracking](https://arize.com/docs/phoenix/tracing/how-to-tracing/cost-tracking)
- [ezop-agentcost publisher description](https://pypi.org/project/ezop-agentcost/)
- [Existing Costwitness product](https://costwitness.com/)
