## GrantWitness: refund-agent

**FAIL** (1 high, 0 medium, 2 low). 1 finding fails the gate: 1 UNUSED_GRANT.

- Holds: 6 tool(s), server offers 6 (no allowlist, so every offered tool counts)
- Used: 3 tool(s) in 6 call(s) across 3 log(s), 0 failed

### Granted and never used (3)

| Severity | Code | Tool | What |
| --- | --- | --- | --- |
| high | `UNUSED_GRANT` | `delete_customer` | `delete_customer` is offered to the agent and was never called in 6 calls. Risk: destructive. |
| low | `UNUSED_GRANT` | `export_all_orders` | `export_all_orders` is offered to the agent and was never called in 6 calls. Risk: read-only. |
| low | `UNUSED_GRANT` | `list_orders` | `list_orders` is offered to the agent and was never called in 6 calls. Risk: read-only. |

### Every tool

| Tool | Risk | Calls | Status |
| --- | --- | --- | --- |
| `delete_customer` | destructive | 0 | unused |
| `export_all_orders` | read-only | 0 | unused |
| `get_order` | read-only | 3 | used |
| `list_orders` | read-only | 0 | unused |
| `refund_order` | write | 2 | used |
| `send_email` | write | 1 | used |

> Note: Only 6 calls in 3 logs. "Never called" means never called in these logs, so audit more runs before removing a grant.
