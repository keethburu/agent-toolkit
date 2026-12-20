---
name: hetzner-overflow
description: Decide whether a bounded public workload should stay local, defer, or use guarded one-shot Hetzner overflow. Never provision without an independently guarded adapter and a verified approval.
---

Use the [overflow CLI](../../hetzner_overflow/README.md), not a direct VM or CI runner command. Let `plan` decide placement from measured capacity, the normal host admission verdict, the job requirements and the trusted quote. Follow its reason; do not conclude that a blocked host is permission to move the job.

Human judgment is needed to classify the exact workload and its dependencies as public and to authorize spending for that immutable input. Escalate those decisions to the workload owner. Prefer reviewed, checksummed public downloads directly on the VM. Never put secrets, private data or caches into the job.

Only run with a conforming adapter and recorded approval. Use `status` and `watch` to inspect work, `cleanup` to stop it, and `reconcile` after an ambiguous handoff. Do not retry provisioning or clear ledger state to try again. A powered-off VM can still bill; report cleanup only after `verify` succeeds. If the required guard or cleanup proof is unavailable, defer and surface the reason.
