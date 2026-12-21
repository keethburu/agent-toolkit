import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "hetzner_attended/README.md"
BASELINE = dict.fromkeys(
    "servers firewalls primary_ips floating_ips volumes load_balancers snapshots ssh_keys".split(),
    [],
)

# Stub the installed helper's CLI, not an adapter. Execute the actual remote
# script against fake guest commands, then simulate the helper's cleanup output.
ONE_SHOT = r'''
import json, subprocess, sys
from pathlib import Path

here = Path(__file__).parent
case = (here / 'case').read_text()
args = sys.argv[1:]
assert args[0] == 'run' and '--local-driver' not in args
for option, value in {'--server-type': 'ccx33', '--location': 'fake',
                      '--image': 'ubuntu-24.04', '--expiry-minutes': '35',
                      '--workload-timeout': '1230', '--token-env': 'TEST_TOKEN_NAME'}.items():
    assert args[args.index(option) + 1] == value
state = Path(args[args.index('--state-dir') + 1])
script = args[args.index('--remote-script') + 1]
manifest = json.loads((here / 'manifest').read_text())
(state / 'vm-manifest.json').write_text(json.dumps(manifest))
try:
    rc = subprocess.run(['/bin/bash', '-seu', '-o', 'pipefail'],
                        input=Path(script).read_text(), text=True,
                        env={'PATH': str(here / 'bin') + ':/usr/bin:/bin'}, check=False).returncode
finally:
    print('FAKE_CLEANUP_ATTEMPTED', flush=True)
    if case not in ('missing', 'cleanup_failure'):
        receipt = json.loads((here / 'receipt').read_text())
        (state / 'teardown-receipt.json').write_text(json.dumps(receipt))
    if case == 'cleanup_failure':
        sys.exit(1)
sys.exit(rc)
'''

GUEST_COMMAND = r'''
import os, sys
from pathlib import Path

name = Path(sys.argv[0]).name
here = Path(__file__).resolve().parent
case = (here / 'case').read_text()
a = sys.argv[1:]
with (here / 'trace').open('a') as trace:
    print(name, *a[:1], file=trace)
if name == 'timeout':
    assert a[:2] == ['--kill-after=10s', '1200s']
    if case in ('timeout', 'no_marker'):
        sys.exit(124 if case == 'timeout' else 0)
    os.execv('/usr/bin/timeout', ['/usr/bin/timeout', *a])
elif name == 'env':
    assert a[:4] == ['-i', 'PATH=/usr/bin:/bin', 'LANG=C', 'bash']
    os.execve('/bin/bash', a[3:], {'PATH': str(here / 'bin') + ':/usr/bin:/bin',
                                   'LANG': 'C', 'TMPDIR': str(here)})
elif name == 'uname':
    print('x86_64')
elif name == 'cloud-init':
    assert a == ['status', '--wait']
elif name == 'curl':
    assert a[0] == '-q' and '--location' not in a
    file = a[a.index('--output') + 1]
    base = 'https://archive.ubuntu.com/ubuntu/pool/main/g/golang-1.22/'
    assert a[-1] == base + file
    assert a[a.index('--proto') + 1] == '=https'
    assert a[a.index('--max-filesize') + 1] in ('19732004', '25911316')
    Path(file).write_bytes(b'synthetic package bytes')
    print('302' if case == 'redirect' else '200')
elif name == 'sha256sum':
    if case == 'hash' or a == [os.path.join(os.getcwd(), 'compiler')]:
        os.execv('/usr/bin/sha256sum', ['/usr/bin/sha256sum', *a])
    assert a == ['--check', '--strict']
    digest, filename = sys.stdin.read().split()
    assert len(digest) == 64 and Path(filename).is_file()
    print(filename + ': OK')
elif name == 'dpkg-deb':
    assert a[0] == '-x'
    if '-src_' in a[1]:
        source = Path(a[2]) / 'usr/share/go-1.22/src/cmd/compile/main.go'
        source.parent.mkdir(parents=True)
        source.touch()
    else:
        root = Path(a[2]) / 'usr/lib/go-1.22'
        (root / 'bin').mkdir(parents=True)
        (root / 'pkg').mkdir()
        (root / 'bin/go').symlink_to(here / 'bin/go')
elif name == 'go':
    assert os.environ['CGO_ENABLED'] == '0' and os.environ['GOPROXY'] == 'off'
    assert os.environ['GOTOOLCHAIN'] == 'local'
    assert (Path(os.environ['GOROOT']) / 'src/cmd/compile/main.go').is_file()
    if a[0] == 'build':
        Path(a[a.index('-o') + 1]).write_bytes(b'fake compiler')
    elif a[0] == 'test':
        assert '-count=1' in a and a[-1] == 'cmd/compile/...'
        sys.exit(7 if case == 'test_failure' else 0)
    else:
        assert a == ['version']
'''


class AttendedTests(unittest.TestCase):
    def run_example(self, case, receipt_changes=None):
        with tempfile.TemporaryDirectory() as tmp:
            here = Path(tmp)
            (here / "case").write_text(case)
            (here / "ephemeral.py").write_text(ONE_SHOT)
            bin_dir = here / "bin"
            bin_dir.mkdir()
            guest = here / "guest"
            guest.write_text(f"#!{sys.executable}\n{GUEST_COMMAND}")
            guest.chmod(0o700)
            for command in "timeout env uname cloud-init curl sha256sum dpkg-deb go".split():
                (bin_dir / command).symlink_to(guest)
            manifest = dict(
                run_id="synthetic", server_id=1, firewall_id=2, ssh_key_id=3,
                primary_ip_ids=[4, 5], pre_baseline=BASELINE,
            )
            receipt = dict(
                run_id="synthetic", server_id=1, deleted_servers=[1],
                deleted_firewalls=[2], deleted_ssh_keys=[3], verified_primary_ips_404=[4, 5],
                zero_residual_billable_resources=True, pre_baseline=BASELINE,
                post_snapshot=BASELINE,
            )
            receipt.update(receipt_changes or {})
            (here / "manifest").write_text(json.dumps(manifest))
            (here / "receipt").write_text(json.dumps(receipt))

            state = here / "state"
            invocation = GUIDE.read_text().split("```bash\n", 1)[1].split("\n```", 1)[0]
            for placeholder, value in {
                "absolute path to installed hetzner_ephemeral.py": here / "ephemeral.py",
                "approved token variable name": "TEST_TOKEN_NAME",
                "absolute path to a fresh directory under private persistent storage": state,
                "approved location offering ccx33": "fake",
                "approved unique run name prefix": "fake",
            }.items():
                invocation = invocation.replace(f"'<{placeholder}>'", shlex.quote(str(value)))
            result = subprocess.run(
                ["/bin/bash", "-c", invocation], cwd=ROOT, capture_output=True,
                text=True, timeout=10, env={"PATH": "/usr/bin:/bin", "HOME": tmp},
            )
            log = (state / "run.log").read_text()
            self.assertIn("FAKE_CLEANUP_ATTEMPTED", log)
            self.assertTrue((here / "trace").exists(), log)
            return result, log, (here / "trace").read_text(), (state / "run.exit").read_text()

    def test_build_and_test_accept_with_cleanup(self):
        result, log, trace, _ = self.run_example("success")
        self.assertEqual(result.returncode, 0, (result.stderr, log))
        self.assertIn("ATTENDED_GO_COMPILER_OK", log)
        steps = trace.splitlines()
        verified = [i for i, step in enumerate(steps) if step == "sha256sum --check"]
        self.assertEqual(len(verified), 2)
        self.assertLess(verified[-1], steps.index("dpkg-deb -x"))
        self.assertLess(steps.index("go build"), steps.index("go test"))
        self.assertIn("Recorded teardown evidence matches", result.stdout)

    def test_workload_failure_and_timeout_still_check_cleanup(self):
        for case, rc in (("test_failure", 7), ("timeout", 124), ("hash", 1), ("redirect", 1)):
            with self.subTest(case=case):
                result, log, trace, saved_rc = self.run_example(case)
                self.assertEqual(result.returncode, rc, (result.stderr, log))
                self.assertEqual(int(saved_rc), rc)
                self.assertIn("Recorded teardown evidence matches", result.stdout)
                self.assertNotIn("ATTENDED_GO_COMPILER_OK", log)
                if case != "test_failure":
                    self.assertNotIn("dpkg-deb", trace)

    def test_zero_exit_with_cleanup_but_without_workload_marker_fails(self):
        result, log, _, saved_rc = self.run_example("no_marker")
        self.assertEqual(int(saved_rc), 0)
        self.assertNotIn("ATTENDED_GO_COMPILER_OK", log)
        self.assertIn("Recorded teardown evidence matches", result.stdout)
        self.assertEqual(result.returncode, 1)
        self.assertIn("No successful workload marker", result.stderr)

    def test_workload_success_does_not_cover_missing_or_bad_proof(self):
        for case, changes in (
            ("missing", {}), ("cleanup_failure", {}),
            ("receipt", {"zero_residual_billable_resources": None}),
            ("receipt", {"zero_residual_billable_resources": False}),
            ("receipt", {"run_id": "wrong-run"}),
            ("receipt", {"verified_primary_ips_404": [4]}),
            ("receipt", {"deleted_servers": []}),
            ("receipt", {"post_snapshot": {**BASELINE, "volumes": [{"id": 6}]}}),
        ):
            with self.subTest(case=case, changes=changes):
                result, log, _, saved_rc = self.run_example(case, changes)
                self.assertIn("ATTENDED_GO_COMPILER_OK", log)
                self.assertEqual(int(saved_rc), int(case == "cleanup_failure"))
                self.assertEqual(result.returncode, 1, (result.stdout, result.stderr))
                self.assertIn("Teardown not verified", result.stderr)
