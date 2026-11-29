## GrantWitness: refund-agent

**FAIL** (2 high, 2 medium, 2 low). 2 findings fail the gate: 1 UNGRANTED_CALL, 1 LIMIT_EXCEEDED.

- Holds: 3 tool(s), server offers 6 (allowlist from the policy file)
- Used: 3 tool(s) in 8 call(s) across 4 log(s), 0 failed

### Used and never granted (1)

| Severity | Code | Tool | What |
| --- | --- | --- | --- |
| high | `UNGRANTED_CALL` | `send_email` | `send_email` was called 1 time and the allowlist does not grant it. Seen at run-2.jsonl:4. Risk: write. |

### Used outside a declared limit (1)

| Severity | Code | Tool | What |
| --- | --- | --- | --- |
| high | `LIMIT_EXCEEDED` | `refund_order` | `refund_order` was called 1 time outside a limit: `amount_cents` breaks max: 10000. run-4.jsonl:3  amount_cents=12000 |

### Granted and never used (1)

| Severity | Code | Tool | What |
| --- | --- | --- | --- |
| low | `UNUSED_GRANT` | `list_orders` | `list_orders` is granted and was never called in 8 calls. Risk: read-only. |

### Offered by the server, not granted (2)

| Severity | Code | Tool | What |
| --- | --- | --- | --- |
| medium | `EXPOSED_UNGRANTED` | `delete_customer` | The server offers `delete_customer` and the allowlist does not grant it. Risk: destructive. Nothing called it. Check that the client hides it from the agent. |
| medium | `EXPOSED_UNGRANTED` | `export_all_orders` | The server offers `export_all_orders` and the allowlist does not grant it. Risk: read-only (marked high by the policy file). Nothing called it. Check that the client hides it from the agent. |

### Grants that match no tool (1)

| Severity | Code | Tool | What |
| --- | --- | --- | --- |
| low | `STALE_GRANT` | `issue_store_credit` | The allowlist grants `issue_store_credit` and the server offers no such tool. |

### Every tool

| Tool | Risk | Calls | Status |
| --- | --- | --- | --- |
| `delete_customer` | destructive | 0 | offered, not granted |
| `export_all_orders` | read-only (marked high by the policy file) | 0 | offered, not granted |
| `get_order` | read-only | 4 | used |
| `list_orders` | read-only | 0 | unused |
| `refund_order` | write | 3 | used |
| `send_email` | write | 1 | called, not granted |

> Note: Only 8 calls in 4 logs. "Never called" means never called in these logs, so audit more runs before removing a grant.
