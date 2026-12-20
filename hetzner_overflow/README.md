# Guarded Hetzner overflow

A one-shot overflow controller for public, bounded work. It does not execute local jobs, retain an idle VM for the next job, install anything, or ship a live provider adapter. Without an independently guarded adapter, execution is **unavailable**, not a fallback to an ordinary VM helper. The included tests exercise the controller against offline fakes only. The [Hetzner capability assessment](hetzner-capability-assessment.md) records why the public provider contract does not establish v1 conformance and what would be required before a separately approved trial.

## Commands

Run from the checkout with Python 3.10+ on Linux. For shorthand in an interactive shell, `alias overflow='python3 -B -m hetzner_overflow'`.

- `overflow plan job.json policy.json capacity.json --approval approval.json --quote quote.json` — read-only proposal, with `placement` (`local`, `offload`, `defer`, `approval`) and a stable `reason`. Omit missing approval or quote; `--at` freezes time for replay. `offload` is not a reservation.
- `overflow --state "$OVERFLOW_STATE" init policy.json "$ADAPTER" --capacity capacity.json` — operator-only, one-time local ledger initialization. Use a new absolute directory on a local filesystem with durable SQLite commit and POSIX locks. `OVERFLOW_STATE` can supply the path to all subsequent commands.
- `overflow run job.json policy.json capacity.json --approval approval.json --quote quote.json` — recheck, reserve, launch once, watch and retire. `start` does just admission and launch; it does not disarm the adapter's independent reaper. `local` means use the normal host-admitted local workflow, not “launch locally now.”
- `overflow status` — job phases, deadlines, progress and remaining reserved budget; no adapter calls. `overflow tick job-id` checks once; `overflow watch job-id` polls while running. Interrupting a watcher does not cancel the job or release its slot.
- `overflow cleanup job-id` — fence creation, delete owned resources and verify. `overflow reconcile job-id` does the same for an incomplete/ambiguous handoff; it will not cancel a healthy running job. Never try to resolve ambiguity by picking a new ID, deleting the ledger or initializing another root.
- `overflow verify job-id` — check the saved evidence for that job offline. A successful result is explicitly `zero_residual_billable_resources: true`; it is not a new account-wide audit. Shutdown or loss of SSH never counts as deletion.

`plan` returns zero for any well-formed proposal response. `run`/`watch` return nonzero for a refused proposal, an unverified outcome or a remote workload that did not succeed. A verified receipt can still exist for a failed or timed-out workload. `status` and `verify` work even if the configured adapter is gone. Keep the private ledger (including durable reservations and receipts) for the lifetime of the project budget; never publish it. The controller does not log adapter stderr or emit job bodies, manifests, resource IDs or keys on stdout. Its private ledger does retain the approved public job and provider proof.

## Planner input contracts

Inputs are UTF-8 JSON. Except for standalone `plan --at`, timestamps are evaluated against the current Unix time in seconds. Sizes are integer free/required logical CPU slots and MiB. Money is integer gross micro-EUR. Identifiers are lowercase letters/digits/hyphens, at most 63 characters. These are synthetic illustrations, not usable cloud settings:

```json
{"id":"example-build","owner":"example-team","cpu":4,"ram_mib":8192,"runtime_s":3600,"idle_s":90,"privacy":"public","script":"printf 'Synthetic job\\n'\n","dependencies":[]}
```

```json
{"owner":"example-team","project":"example-project","profile":{"server_type":"example-type","location":"example-location","image":"example-image","cpu":8,"ram_mib":16384},"run_micros":500000,"total_micros":1000000}
```

- **Capacity** is an array of ascending `{ "at": ..., "cpu": ..., "ram_mib": ..., "host": "allow" }` samples from the operator's trusted, continuously refreshed host-admission source. The controller does not install a collector or infer host clearance from CPU/RAM. Free slots and memory must measure usable headroom after applicable cgroup/quota, competing reservations and host safety headroom. `host` is the authoritative admission verdict for running this controller/admitting work; `unknown` and `defer` are never overridden. The trailing contiguous window must span at least 60 seconds, have gaps no longer than 45 seconds, and end within 30 seconds. All samples must fit for `local`; all must fall short for overflow; a mixed window defers. Publish the evidence atomically, read-only to job submitters. `init` binds the trusted source path; execution refuses a different source or evidence writable by other users.
- **Approval** is `{ "approval_ref": ..., "input_sha256": ..., "expires_at": ..., "max_micros": ... }`. The authorized owner reviews the exact public script and dependencies, then approves the `input_sha256` from `plan`. A separate authority must record the grant under `approval_ref`; a caller-supplied JSON file is not proof of authorization. The adapter independently resolves and checks the grant. The digest covers the exact parsed job and policy together as `{"job":...,"policy":...}`, using ASCII-escaped compact JSON with sorted object keys; array order and string contents are preserved. Editing the job, owner, profile or budget policy invalidates approval. `unknown` privacy requires review; `private` cannot offload. No credential material, private source, local-driver environment, cache uploads or signed URLs belong in a job. Record each public dependency as `{"url": "https://example.invalid/artifact", "sha256": "<64 lowercase hex characters>"}`. Prefer direct verified downloads on the VM; do not smuggle an upload or mutable input into the approved script.
- **Quote** is the guarded price/admission envelope described in [adapter-v1.md](adapter-v1.md). `plan` can read an exported quote; `start`/`run` require a new adapter response and reread the capacity file after that call. The quote must still be fresh, compatible and no more expensive. A price increase requires a new proposal. `runtime_s` is the whole lease from reservation (including provisioning), limited to 60–7200 seconds; `idle_s` limits time without workload progress after readiness. The reservation rounds the lease plus five minutes for verified disposal up to started billing hours, including server, network and all other charges. It never refunds locally or assumes a stopped server is free. One active or unresolved reservation occupies the entire project slot. Launch IDs are unique, and a submitted job ID cannot be launched again, even after verified cleanup.

`plan` has no access to the live ledger/reservations; execution checks the local remaining budget, single slot and job-ID uniqueness under lock, in addition to the guarded adapter's project-wide controls. Scope and lifetime cap are bound at initialization. Closing a job releases only the slot, not its reserved spend. A project with unreconciled resources stays blocked rather than silently accepting drift.

## Why the installed helpers are not execution adapters

The existing temporary-VM helper has useful pinned-SSH and single-source firewall behavior. Its ordinary `run`/`up` CLI cannot accept a pre-created launch identity, verify an independent grant, enforce an all-in price/budget before provisioning, or guarantee independent deletion. It can lose its manifest between a provider create and a local write; its VM poweroff timer is not a billing stop. The existing cleanup helper documents the eight-inventory baseline and 404/receipt contracts reused here. Its `snapshot` CLI does not prove pagination completeness; its teardown and sweep CLIs cannot fence a delayed create or prove this controller's project ownership. Do not wrap those CLIs and claim guarded v1 conformance. Their existing manual workflows and CI runner tooling are outside this module; none are invoked by the controller.

## Offline checks

```sh
python3 -B -m unittest discover -s tests -v
git diff --check
```

The fake provider models a lost launch response, project exclusivity, deletion evidence and drift. A separate process-loss test exits after reservation without unwinding the controller. Neither the tests nor an ordinary checkout require cloud credentials or an installed helper.
