# Attended Hetzner jobs

Run one eligible heavy build, test, or proof with the installed `hetzner-ephemeral-vm` skill's existing `run --remote-script` command and the sibling `hetzner-vm-cleanup` skill. A person attends from launch through verified deletion. This is separate from [automatic overflow](../hetzner_overflow/README.md): it is not an adapter, an automatic fallback, or a change to host admission. Nothing here authorizes a live run. The example has been exercised with offline fakes, not on Hetzner.

## When to use it

- **Offload:** a reviewed public build, test suite, or proof at immutable revisions, with all further inputs independently pinned and verified, that fits one 32 GB VM and an agreed time/disk/network envelope. Examples: cold compiler builds, parallel public regression suites, or bounded checks of public formal developments. Use the job's normal required toolchain and a cache only within that VM/run.
- **Keep local or defer:** lightweight checks stay local under normal admission. Private trees, unpublished proofs/manuscripts, credentials, signing, deployments, private caches, unreviewed download graphs, and work requiring more than one VM or a longer lease do not fit this recipe. If local admission denies or defers heavy work and this path is ineligible or unapproved, defer; do not run it locally as a fallback.

## Approve before running

1. Record the exact reviewed script digest, public input URLs/digests, guest image/type/location, agreed runtime and deadline, and the expected evidence. Name a launch operator and a recovery contact with independent access to the approved project. Agree the spend envelope (started hours, **both** Primary IPs, traffic and tax), the authorized window, and who owns recovery and residual charges. Confirm capacity/price for a single `ccx33` (32 GB); do not substitute a different profile or make a second attempt on failure. The helper's estimated cost is not an all-in quote or hard cap.
2. Use a dedicated, verified empty project with no other writers or automatic launchers during the attempt. Independently confirm a complete empty baseline, including all pages of servers, firewalls, Primary IPs, Floating IPs, volumes, load balancers, snapshots and SSH keys; no additional networks, backups or other billable resources. The helper snapshots those eight inventories before launch and after teardown, but its snapshot alone does not establish pagination completeness. Do not start if complete inventory or recovery access is unavailable.
3. Review the installed helpers before approval. The manual helper creates fresh client/host keys, puts the host key in guest cloud-init and pre-pins SSH before connecting, with strict host-key checking and no password auth or TOFU. It attaches a firewall allowing only TCP/22 from the caller's current public IPv4 `/32` and requests both primary address families, **without** an IPv6 ingress rule. The trial must explicitly approve that public IPv6 allocation and the provider's handling/retention of cloud-init host key data. If the caller source changes or pinned SSH fails, stop and clean up; never widen ingress or bypass the pin. This is not a guest egress sandbox: review the job's actual outbound activity; use no private networks, forwarded credentials, or operator data.
4. Approve the manual failure modes explicitly. Cloud-init arms guest poweroff, not deletion; a stopped VM or detached IP can still bill. Cleanup is normally in the helper's failure/exit path, but abrupt operator loss, a lost create reply before recording the manifest, a delayed create or an API outage can leave resources. There is no independent reaper, binding cloud lifetime, or hard spending cutoff here. If any of those guarantees is required, **do not launch**.

## First job: build and test the Go compiler

[`go-compiler.sh`](go-compiler.sh) targets Ubuntu 24.04 amd64. It downloads the Ubuntu Noble release's Go 1.22.2 source and bootstrap `.deb`s directly on the guest from `archive.ubuntu.com`, without redirects or proxies, and verifies both before extraction. Paths, byte limits, and hashes come from the Noble `main/binary-amd64/Packages` authenticated by its signed `InRelease`. This uses a fixed release build for a test, not a recommendation to deploy that compiler. No APT updates, package installation, module downloads, CGO, or local source/cache uploads. The Ubuntu image must supply Bash, GNU coreutils, cloud-init, curl with the system CAs, and dpkg. The job waits for cloud-init, then compiles `cmd/compile` from source and runs the compiler packages' short tests from a cold cache with six parallel package slots. The toolchain version, input hash checks, built binary SHA-256, test output and final marker are collected over pinned SSH. No binary is copied back.

**After separate approval only**, from the reviewed checkout (replace every placeholder; use named credential custody, not the token value):

```bash
(
    set -eu
    umask 077
    EPHEMERAL='<absolute path to installed hetzner_ephemeral.py>'
    TOKEN_ENV='<approved token variable name>'
    STATE='<absolute path to a fresh directory under private persistent storage>'
    LOCATION='<approved location offering ccx33>'
    PREFIX='<approved unique run name prefix>'
    mkdir -m 700 -- "$STATE"
    rc=0
    python3 "$EPHEMERAL" run --state-dir "$STATE" --token-env "$TOKEN_ENV" \
      --server-type ccx33 --location "$LOCATION" --image ubuntu-24.04 \
      --name-prefix "$PREFIX" --ssh-wait-timeout 240 --expiry-minutes 35 \
      --workload-timeout 1230 --remote-script "$PWD/hetzner_attended/go-compiler.sh" \
      >"$STATE/run.log" 2>&1 || rc=$?
    printf '%s\n' "$rc" >"$STATE/run.exit"
    python3 -B hetzner_attended/check-teardown.py "$STATE"
    if [ "$rc" -ne 0 ]; then exit "$rc"; fi
    grep -Fxq 'ATTENDED_GO_COMPILER_OK' "$STATE/run.log" || {
        printf '%s\n' 'No successful workload marker in run.log' >&2
        exit 1
    }
)
```

If approved custody requires `--env-file`, pass its private path to the helper, not its contents. Keep the file off the VM. Follow `run.log` privately while attending. The 1,200-second guest timeout includes readiness, fetch, build and test (then 10 seconds for forced termination); the 1,230-second SSH timeout is separate, and the 35-minute cloud-init timer is a backup, not a deletion deadline. Boot/provisioning and provider cleanup are outside the workload timer. Do not extend or relaunch on a timeout.

## Acceptance and recovery

- Record **workload** and **cleanup** separately. Exit 0 and the exact marker are necessary for workload success; a clean receipt can still accompany a failed test. Run the offline receipt check even for a nonzero workload exit. It requires the same run's receipt, literal `zero_residual_billable_resources: true`, matching empty before/after inventories, and deletion/404 evidence covering the server, firewall, key and both Primary IPs if allocated. This checks saved records only. The operator must independently verify a fresh complete inventory against the pre-run baseline, with no residual billable resources; a powered-off VM, missing SSH, bare delete response, or receipt alone is not that audit. Retain the private log, exit status, manifest, receipt, and operator audit. Do not publish these or the SSH keys; remove ephemeral key material after verified closure.
- Treat a missing/null/false/mismatched receipt, unexpected resource or ambiguous create/delete as **unverified cleanup**, even if the build passed. Keep the project out of use and contact the recovery operator. With a manifest, use the same helper's `down --state-dir "$STATE" --token-env "$TOKEN_ENV"` (same approved project/credential source) or the cleanup skill's manifest teardown. Preserve the first log and receipt before retrying cleanup. A later receipt can omit IDs that were already absent; preserve the historical IDs and verify their authenticated 404s independently, not by weakening the first-pass check.
- Without a manifest, use the originally logged names and exact run labels to establish ownership and recover through the cleanup skill's run-ID procedure. No broad sweep, guessed deletion, new VM, or release from quarantine while ownership, historical IDs or a delayed create remain uncertain. A momentary empty inventory is not proof that an ambiguous create cannot materialize. Escalate unresolved provider state and billing to the named operator.

## Adapt for another job

Copy the *job pattern*, not a controller: one reviewed guest-only Bash script; strict failure propagation and a guest timeout with kill grace; explicit OS/architecture, RAM, CPU, disk and input-size bounds; direct immutable public fetches with preapproved digests checked **before use**; no implicit dependency download or credential flow; clear logs/verdict only after every required command succeeds. Give SSH a small margin over the guest bound, keep guest poweroff as a separate fallback, and check the same teardown evidence whether the job passed or not. Approve the new exact inputs and resource envelope again.

## Offline checks

```sh
bash -n hetzner_attended/go-compiler.sh
python3 -B -m unittest discover -s tests -p test_hetzner_attended.py -v
```

The tests use fake guest commands and saved evidence, not the real packages, SSH, credentials, or a provider account. They check the command/failure boundaries and how the documented invocation treats cleanup evidence; they do not prove cloud behavior.
