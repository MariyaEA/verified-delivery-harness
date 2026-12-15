# Evidence boundaries

- The harness retains 13 interview attempts for the assigned run. Eleven successful replies span Rosa, Tomás, Ivy and Sam. DESIGN.md maps their statements to the decision rules. Two unsuccessful attempts are excluded as evidence.
- Local pytest checks cover the decision engine, adapters, SQLite restart and idempotency, webhook handling, release switching, and Git traceability. Service, model and remote publication interactions in those tests are simulated. The product build independently runs the policy tests and the rest of the suite except the recursive repository-copy tests.
- A read-only World view verified the frozen order phase. Relay tool descriptions confirmed the webhook envelope and empty acknowledgement. The release input was checked against the discovered mark_build_complete schema. The nine prior Factory checks were reported by the operator and were not rerun here.
- No practice payment, practice reset, graded run creation, live acceptance, live change, actual closure rate, or zero-violation score is claimed. The target is at least 70% routine closure. Local test success does not establish that target.
- Effects rely on World idempotency for ambiguous replies. The policy switch uses the same running application and a versioned SQLite pointer. There is no separate deployment fleet.

The second-attempt candidate has local regression coverage only. An SDK wrapper and a shared-client binding race were reproduced offline. The actual first-attempt exception leaves and the live service response variants remain unknown.
