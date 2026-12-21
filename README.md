# agent-toolkit

Reusable agent skills, infrastructure automation and cross-harness tools.

- [Attended Hetzner jobs](hetzner_attended/README.md): manual one-shot runbook for approved public builds, tests, and proofs, with a pinned compiler job and offline teardown checks.
- [Guarded Hetzner overflow](hetzner_overflow/README.md): deterministic placement, a persistent reservation ledger, and cleanup verification for one-shot public jobs. Includes offline tests and a [thin skill](skills/hetzner-overflow/SKILL.md); live execution requires an independently guarded adapter.

## Offline CI

Run the full suite from the repository root on Linux with Python 3.12:

```sh
python3 -B .github/ci/offline-tests.py
```

Put standard-library `unittest` cases in `tests/test_*.py`. Use local fakes for cloud and AI integrations, including error and recovery paths. The test job runs with an empty environment apart from basic runtime settings, a temporary home, and no network. It fails on discovery errors, empty test files, or skipped cases. When `hetzner_attended/`, `hetzner_overflow/`, or `agent-delegate` is present, its corresponding suite must be present and discoverable.

The hygiene job lints workflows with actionlint and Python with Ruff. It checks Ruff formatting for the CI Python files and whitespace and conflict markers across tracked files, without requiring the feature branches to reformat their code. Gitleaks scans the checked-out tree and its reachable history. These checks do not rewrite files or need credentials for external services. Tool downloads use versioned public releases and verified digests.

The `Offline CI` workflow runs on every pull request and every push to `main`. Its aggregate check is **`Offline CI required`**. After this workflow lands on `main`, bring pending branches up to date with `main` and verify that this check passes on the new revision. Maintainers can require that check in the `main` ruleset; requiring the check is separate from adding the workflow.

## `agent-delegate`

Run one bounded analysis turn with Antigravity CLI (`agy -p`) and Gemini Neon
(Low). Use `investigate` to explain behavior from source or documentation,
`critique` to review an architecture, or `compare` to assess alternatives. These
are advisory results, not implementation, long-running work, or validation.

```sh
./agent-delegate check
./agent-delegate investigate --brief ./approved-brief.txt
./agent-delegate critique --brief ./approved-brief.txt --timeout 45
./agent-delegate compare --brief ./approved-brief.txt
```

The brief is a regular UTF-8 file of at most 128 KiB. Inline the task and only
source/documentation excerpts authorized for the native service. Paths, URLs,
and mentions in the brief never grant access to more material. The default
wall-clock budget is 75 seconds (override with `--timeout 1..180`); it includes
preflight and best-effort quota collection. The wrapper does not retry or select
an alternate model. The execution policy is fixed; model prose is not reproducible.

### Prerequisites and containment

- Linux x86-64 with Debian-style glibc paths, Python 3.10+, Bubblewrap with
  user/PID namespaces, and a trusted `agy` 1.6.1 and `bwrap` on `PATH`. Other AGY
  versions are not assumed compatible.
- Set `AGENT_DELEGATE_AUTH_FILE` to the absolute path of an owner-only native
  `antigravity-unified-session` file from a **dedicated AGY subscription sign-in**.
  Provision it separately using AGY's own sign-in in an isolated profile that
  supports native file-backed login. The command does not log in, export
  keyring credentials, or accept API keys, billing/project or provider
  overrides. If the subscription only authenticates through a desktop keyring,
  this command reports `auth_unavailable` rather than mounting the bus or home.
- AGY gets a fresh temporary home, an empty read-only workspace, and no shell,
  shared server, or inherited environment. The native session file is copied
  into private tmpfs; no profile directory, project files or conversations are
  mounted. The sandbox shares networking for native auth and inference; it is
  not a network-egress filter. CLI telemetry is disabled and CLI logs and raw
  diagnostics are not retained or returned. The native inference service still
  receives the authorized brief and applies its own data handling terms.
- Before releasing any brief, the same print session must report the pinned
  model, the packaged no-tools profile, and effective `strict` permissions. In
  print mode no approval is possible. Any observed tool step, denied action,
  model mismatch, or invalid/truncated result is rejected. `check` performs
  those startup checks and closes stdin without submitting any prompt; it is
  not a live inference or quota test.

### Machine contract (v1)

Each invocation emits one JSON object on stdout, and exits zero only for `ok`:

```json
{"version":1,"status":"ok","reason":"ok","result":"","model":"gemini-4-neon-low","elapsed_ms":1250,"usage":null}
```

`result` is a string (empty for `check` and errors) and must be treated as
untrusted prose. `elapsed_ms` is local monotonic wall time. `usage` is `null`
or contains available token counts and, when available, `account_quota`, an
array of anonymous numeric bucket readings. The quota reports account-wide
remaining meters, not the turn's cost or guaranteed capacity for Neon.

Consumers should branch on `status`, not on provider diagnostics:

- `unavailable`: `agy_missing`, `agy_unsupported`, `auth_unavailable`,
  `containment_unavailable`, `containment_unverified`, `model_unavailable`,
  `model_unverified`, or `preflight_timeout`. No brief is submitted when a
  preflight cannot establish capability.
- `failed`: `invalid_arguments`, `invalid_brief`, `tool_denied`, `agy_fallback`,
  `agy_failed`, `model_mismatch`, `invalid_output`, `timeout`, or `interrupted`.
  A model turn may have started; do not assume retrying is free.

Run the offline executable-boundary tests with
`python3 -B -m unittest discover -s tests`.
