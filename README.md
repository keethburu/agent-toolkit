# agent-toolkit
Reusable agent skills, infrastructure automation and cross-harness tools.

- [Guarded Hetzner overflow](hetzner_overflow/README.md): deterministic placement, a persistent reservation ledger, and cleanup verification for one-shot public jobs. Includes offline tests and a [thin skill](skills/hetzner-overflow/SKILL.md); live execution requires an independently guarded adapter.

## Offline CI

Run the full suite from the repository root on Linux with Python 3.12:

```sh
python3 -B .github/ci/offline-tests.py
```

Put standard-library `unittest` cases in `tests/test_*.py`. Use local fakes for cloud and AI integrations, including error and recovery paths. The test job runs with an empty environment apart from basic runtime settings, a temporary home, and no network. It fails on discovery errors, empty test files, or skipped cases. When `hetzner_overflow/` or `agent-delegate` is present, its corresponding suite must be present and discoverable.

The hygiene job lints workflows with actionlint and Python with Ruff. It checks Ruff formatting for the CI Python files and whitespace and conflict markers across tracked files, without requiring the feature branches to reformat their code. Gitleaks scans the checked-out tree and its reachable history. These checks do not rewrite files or need credentials for external services. Tool downloads use versioned public releases and verified digests.

The `Offline CI` workflow runs on every pull request and every push to `main`. Its aggregate check is **`Offline CI required`**. After this workflow lands on `main`, bring pending branches up to date with `main` and verify that this check passes on the new revision. Maintainers can require that check in the `main` ruleset; requiring the check is separate from adding the workflow.
