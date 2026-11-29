## GrantWitness: refund-agent

**PASS** (0 high, 0 medium, 0 low). Every call was granted and inside its limits, and no high-risk grant sits unused.

- Holds: 3 tool(s), server offers 3 (allowlist from the policy file)
- Used: 3 tool(s) in 6 call(s) across 3 log(s), 0 failed

### Every tool

| Tool | Risk | Calls | Status |
| --- | --- | --- | --- |
| `get_order` | read-only | 3 | used |
| `refund_order` | write | 2 | used |
| `send_email` | write | 1 | used |

> Note: Only 6 calls in 3 logs. "Never called" means never called in these logs, so audit more runs before removing a grant.
