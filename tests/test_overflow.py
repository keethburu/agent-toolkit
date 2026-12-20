"""Offline contract tests. No installed helpers, credentials, SSH or cloud calls."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from hetzner_overflow.control import Adapter, Controller, database, initialize, status, verify
from hetzner_overflow.policy import Refusal, digest, plan


# Independent fixture: the eight inventories required by the cleanup contract.
EMPTY = dict.fromkeys(("servers", "firewalls", "primary_ips", "floating_ips", "volumes",
                       "load_balancers", "snapshots", "ssh_keys"), ())
NOW = 1_800_000_000


def blank():
    return {k: [] for k in EMPTY}


def job(job_id="build-a"):
    return {"id": job_id, "owner": "test-team", "cpu": 4, "ram_mib": 8192,
            "runtime_s": 3600, "idle_s": 60, "privacy": "public", "script": "printf hello\n", "dependencies": []}


def policy():
    return {"owner": "test-team", "project": "example-project", "run_micros": 300, "total_micros": 400,
            "profile": {"server_type": "synthetic", "location": "example", "image": "example-linux",
                        "cpu": 8, "ram_mib": 16384}}


def samples(now=NOW, cpu=2):
    return [{"at": now - elapsed, "cpu": cpu, "ram_mib": 8192, "host": "allow"} for elapsed in (60, 30, 0)]


def approved(work, rules, now=NOW):
    return {"approval_ref": "synthetic-grant", "input_sha256": digest({"job": work, "policy": rules}),
            "expires_at": now + 60, "max_micros": 250}


def quote(rules, now=NOW):
    return {**{k: rules[k] for k in ("owner", "project", "profile")}, "checked_at": now, "expires_at": now + 30,
            "hourly_micros": 100, "project_limit_micros": rules["total_micros"],
            "project_remaining_micros": rules["total_micros"],
            "guards": ["project_exclusive", "complete_inventory", "fenced_launch", "independent_reaper",
                       "hard_spend_limit", "pinned_ssh", "ipv4_32_only", "verified_public_downloads", "approval_verified"]}


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.work, self.rules = job(), policy()
        self.approval = approved(self.work, self.rules)
        self.quote = quote(self.rules)

    def decision(self, evidence=None):
        return plan(self.work, self.rules, evidence if evidence is not None else samples(),
                    self.approval, self.quote, NOW)

    def test_sustained_capacity_not_a_single_sample(self):
        self.assertEqual(self.decision(samples(cpu=4))["placement"], "local")
        mixed = samples()
        mixed[-1]["cpu"] = 8
        self.assertEqual(self.decision(mixed)["reason"], "capacity_unsettled")
        self.assertEqual(self.decision(samples()[1:])["reason"], "capacity_not_sustained")
        self.assertEqual(self.decision(samples(NOW - 31))["reason"], "capacity_stale")
        mixed = samples()
        mixed[-1]["host"] = "defer"
        self.assertEqual(self.decision(mixed)["reason"], "host_guard_not_clear")

    def test_approval_is_bound_to_exact_remote_input_and_scope(self):
        self.assertEqual(self.decision()["placement"], "offload")
        self.work["script"] += "exit 4\n"
        self.assertEqual(self.decision()["reason"], "approved_input_changed")
        self.work["owner"] = "another-team"
        self.assertEqual(self.decision()["reason"], "ownership_mismatch")
        self.work = job()
        self.approval["expires_at"] = NOW
        self.assertEqual(self.decision()["reason"], "approval_expired")
        self.approval = None
        self.assertEqual(self.decision()["placement"], "approval")
        self.work["privacy"] = "private"
        self.assertEqual(self.decision()["reason"], "private_workload")
        self.work["privacy"] = "unknown"
        self.assertEqual(self.decision()["reason"], "privacy_review_required")

    def test_all_in_round_up_and_missing_provider_controls(self):
        # A 60-minute deadline plus deletion allowance crosses into a second billed hour.
        self.assertEqual(self.decision()["reserved_micros"], 200)
        self.approval["max_micros"] = 199
        self.assertEqual(self.decision()["reason"], "run_budget_exceeded")
        self.approval["max_micros"] = 200
        self.quote["project_remaining_micros"] = 199
        self.assertEqual(self.decision()["reason"], "project_budget_exhausted")
        self.quote = quote(self.rules, NOW - 31)
        self.assertEqual(self.decision()["reason"], "quote_stale")

    def test_each_v1_guard_is_required_for_an_offload_proposal(self):
        # The synthetic quote lists all nine claims from the v1 adapter contract.
        self.assertEqual(self.decision()["placement"], "offload")
        guards = self.quote["guards"]
        for missing in guards:
            with self.subTest(missing=missing):
                self.quote["guards"] = [guard for guard in guards if guard != missing]
                decision = self.decision()
                self.assertEqual((decision["placement"], decision["reason"]),
                                 ("defer", "guarded_adapter_unavailable"))

    def test_reject_credential_like_dependency_urls(self):
        self.work["dependencies"] = [{"url": "https://example.invalid/a?signature=synthetic", "sha256": "0" * 64}]
        self.assertEqual(self.decision()["reason"], "invalid_job")


class FakeProvider:
    path = "/synthetic/guarded-adapter"

    def __init__(self, case):
        self.case = case
        self.calls = []
        self.resources = blank()
        self.unfenced = False
        self.fail_start = None
        self.delay_create = False
        self.pending_create = None
        self.retire_requests = []
        self.fail_observe = None
        self.change_during_prepare = None
        self.wrong_owner = False
        self.drift = False
        self.no_404 = False
        self.retired = blank()
        self.workload_state = "working"
        self.price = 100

    def __call__(self, action, data):
        self.calls.append(action)
        if action == "prepare":
            if self.change_during_prepare:
                self.change_during_prepare()
            current = quote(self.case.rules, self.case.now)
            current["hourly_micros"] = self.price
            return {"quote": current, "baseline": blank()}
        run = data.get("reservation", data)
        scope = {k: run[k] for k in ("project", "owner", "run_id")}
        if action == "start":
            # A second reader (simulating the adapter) must see the durable reservation
            # before the first provider effect, including the immutable approved payload.
            with sqlite3.connect(self.case.root / "ledger.sqlite3") as db:
                row = db.execute("SELECT run_id, phase, reservation FROM runs WHERE job_id=?", (run["job"]["id"],)).fetchone()
            self.case.assertEqual(row[:2], (run["run_id"], "starting"))
            self.case.assertEqual(json.loads(row[2]), run)
            self.case.assertEqual(status(self.case.root)["jobs"][-1]["phase"], "starting")
            self.retired = blank()
            created = dict(blank(), servers=[31], firewalls=[32], ssh_keys=[33], primary_ips=[34])
            if self.delay_create:
                self.pending_create = created
                raise Refusal("adapter_timeout")
            self.resources = created
            if self.fail_start:
                raise self.fail_start
            return {**scope, "resources": self.resources, "source_cidr": "1.1.1.1/32",
                    "host_key_fingerprint": "SHA256:" + "A" * 43}
        if action == "observe":
            if self.fail_observe:
                raise self.fail_observe
            return {**scope, "state": self.workload_state, "progress_at": NOW}
        self.case.assertEqual(action, "retire")
        self.retire_requests.append((run["run_id"], data["manifest"]))
        if self.wrong_owner:
            # A real adapter must identify ownership before deleting anything.
            return self.receipt(dict(scope, owner="other-team"), blank())
        if self.unfenced or self.pending_create is not None:
            return dict(self.receipt(scope, blank()), fenced=False)
        if not self.no_404:
            self.delete_owned()
        return self.receipt(scope, self.resources if self.no_404 else self.retired)

    def delete_owned(self):
        self.retired = {k: sorted(set(self.resources[k] + self.retired[k])) for k in EMPTY}
        self.resources = blank()

    def receipt(self, scope, owned):
        post = blank()
        if self.drift:
            post["volumes"] = [{"id": 88, "name": "unrelated"}]
        return {**scope, "fenced": True, "ownership_verified": True, "inventory_complete": True,
                "owned": owned, "verified_404": blank() if self.no_404 else owned, "post_snapshot": post}


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "ledger"
        self.now, self.work, self.rules = NOW, job(), policy()
        self.evidence = samples
        self.fake = FakeProvider(self)
        self.control = Controller(self.root, self.fake, lambda: self.now)
        initialize(self.root, self.rules, self.fake.path, self.root.parent / "capacity.json")

    def launch(self):
        return self.control.launch(self.work, self.rules, self.evidence,
                                   approved(self.work, self.rules, self.now), quote(self.rules, self.now))

    def test_success_and_persistent_budget(self):
        self.assertEqual(self.launch()["phase"], "running")
        self.assertEqual(status(self.root)["remaining_micros"], 200)
        self.fake.workload_state = "succeeded"
        self.assertEqual(self.control.tick("build-a")["outcome"], "succeeded")
        self.assertTrue(verify(self.root, "build-a")["zero_residual_billable_resources"])
        self.assertEqual(self.fake.resources, blank())
        self.assertEqual(self.fake.retired["servers"], [31])
        self.assertEqual(self.fake.calls, ["prepare", "start", "observe", "retire"])
        with self.assertRaisesRegex(Refusal, "duplicate_job"):
            self.launch()
        self.work = job("build-b")
        self.launch()
        self.control.cleanup("build-b")
        self.work = job("build-c")
        with self.assertRaisesRegex(Refusal, "project_budget_exhausted"):
            self.launch()
        self.assertEqual(self.fake.calls.count("start"), 2)

    def test_recheck_capacity_and_price_after_prepare(self):
        def make_evidence_stale():
            self.now += 31

        self.fake.change_during_prepare = make_evidence_stale
        self.assertEqual(self.launch()["reason"], "capacity_stale")
        self.now = NOW
        self.fake.change_during_prepare = None
        self.fake.price = 101
        with self.assertRaisesRegex(Refusal, "quote_price_increased"):
            self.launch()
        self.assertEqual(self.fake.calls, ["prepare", "prepare"])
        self.assertEqual(status(self.root)["jobs"], [])

    def test_refusal_and_concurrent_slot(self):
        with database(self.root):
            with self.assertRaisesRegex(Refusal, "controller_busy"):
                self.launch()
        self.assertEqual(self.fake.calls, [])
        self.launch()
        self.work = job("build-b")
        with self.assertRaisesRegex(Refusal, "project_slot_reserved"):
            self.launch()
        self.assertEqual(self.fake.calls, ["prepare", "start"])

    def test_deadline_and_idle_trigger_delete_not_shutdown(self):
        self.launch()
        self.now += 60
        self.assertEqual(self.control.tick("build-a")["outcome"], "idle")
        self.assertTrue(verify(self.root, "build-a")["zero_residual_billable_resources"])
        self.work = job("build-b")
        self.evidence = lambda: samples(self.now)
        started = self.launch()
        self.now = started["deadline"]
        self.assertEqual(self.control.tick("build-b")["outcome"], "timed_out")
        self.assertEqual(self.fake.calls[-2:], ["start", "retire"])

    def test_timeout_interruption_and_missing_manifest_reconcile_only_after_fence(self):
        for exc in (Refusal("adapter_timeout"), KeyboardInterrupt()):
            with self.subTest(exc=type(exc).__name__):
                self.fake.fail_start = exc
                with self.assertRaises(type(exc)):
                    self.launch()
                first_id = self.work["id"]
                self.assertEqual(status(self.root)["jobs"][-1]["phase"], "uncertain")
                self.work = job(first_id + "-next")
                with self.assertRaisesRegex(Refusal, "project_slot_reserved"):
                    self.launch()
                self.fake.unfenced = True
                with self.assertRaisesRegex(Refusal, "cleanup_unverified"):
                    self.control.cleanup(first_id, reconcile=True)
                self.fake.unfenced = False
                recovered = Controller(self.root, self.fake, lambda: self.now)
                self.assertEqual(recovered.cleanup(first_id, reconcile=True)["phase"], "closed")
                self.assertTrue(verify(self.root, first_id)["zero_residual_billable_resources"])
        self.assertEqual(self.fake.calls.count("start"), 2)

    def test_delayed_create_stays_reserved_until_fenced_receipt_after_reaping(self):
        self.fake.delay_create = True
        with self.assertRaisesRegex(Refusal, "adapter_timeout"):
            self.launch()
        run_id = status(self.root)["jobs"][0]["run_id"]

        self.assertEqual(self.fake.resources, blank())
        with self.assertRaisesRegex(Refusal, "cleanup_unverified"):
            self.control.cleanup("build-a", reconcile=True)
        with self.assertRaisesRegex(Refusal, "cleanup_unverified"):
            verify(self.root, "build-a")
        self.work = job("build-b")
        with self.assertRaisesRegex(Refusal, "project_slot_reserved"):
            self.launch()

        # Advance the fixture, without any controller call: the create materializes
        # after the first reconcile, and a simulated independent reaper deletes it.
        self.fake.resources, self.fake.pending_create = self.fake.pending_create, None
        self.fake.delete_owned()
        recovered = Controller(self.root, self.fake, lambda: self.now)
        recovered.cleanup("build-a", reconcile=True)
        self.assertEqual(self.fake.retire_requests, [(run_id, None), (run_id, None)])
        self.assertEqual(self.fake.calls, ["prepare", "start", "retire", "retire"])
        with sqlite3.connect(self.root / "ledger.sqlite3") as db:
            receipt = json.loads(db.execute("SELECT receipt FROM runs WHERE job_id='build-a'").fetchone()[0])
        expected = dict(blank(), servers=[31], firewalls=[32], ssh_keys=[33], primary_ips=[34])
        self.assertEqual(receipt["owned"], expected)
        self.assertEqual(receipt["verified_404"], expected)
        self.assertTrue(verify(self.root, "build-a")["zero_residual_billable_resources"])

    def test_process_loss_after_reservation_stays_blocked_across_restart(self):
        pid = os.fork()
        if pid == 0:
            # Exit without unwinding the controller or writing a launch response.
            adapter = self.control.adapter

            class CrashAfterCreate:
                path = adapter.path

                def __call__(self, action, payload):
                    result = adapter(action, payload)
                    if action == "start":
                        (self_case.root / "fake-inventory").write_text(json.dumps(result["resources"]))
                        os._exit(73)
                    return result

            self_case = self
            self.control.adapter = CrashAfterCreate()
            try:
                self.launch()
            finally:
                os._exit(74)
        _, exit_status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(exit_status), 73)
        self.assertEqual(status(self.root)["jobs"][0]["phase"], "starting")
        self.fake.resources = json.loads((self.root / "fake-inventory").read_text())
        self.work = job("build-b")
        with self.assertRaisesRegex(Refusal, "project_slot_reserved"):
            self.launch()
        self.assertEqual(self.fake.calls, [])
        self.control.cleanup("build-a", reconcile=True)
        self.assertEqual(self.fake.retired["servers"], [31])
        self.assertTrue(verify(self.root, "build-a")["zero_residual_billable_resources"])

    def test_wrong_owner_and_baseline_drift_and_missing_404_never_release(self):
        self.launch()
        for failure, reason in (("wrong_owner", "ownership_mismatch"), ("no_404", "cleanup_unverified"),
                                ("drift", "cleanup_baseline_drift")):
            setattr(self.fake, failure, True)
            with self.assertRaisesRegex(Refusal, reason):
                self.control.cleanup("build-a")
            with self.assertRaisesRegex(Refusal, "cleanup_unverified"):
                verify(self.root, "build-a")
            self.assertEqual(status(self.root)["jobs"][0]["phase"], "uncertain")
            setattr(self.fake, failure, False)
        self.control.cleanup("build-a", reconcile=True)
        self.assertTrue(verify(self.root, "build-a")["zero_residual_billable_resources"])

    def test_launch_enforces_binding_before_local_placement(self):
        self.evidence = lambda: samples(self.now, cpu=4)
        wrong_policy = dict(self.rules, project="other-project")
        with self.assertRaisesRegex(Refusal, "ownership_mismatch"):
            self.control.launch(self.work, wrong_policy, self.evidence,
                                approved(self.work, wrong_policy, self.now), quote(wrong_policy, self.now))

    def test_interrupt_during_observe_keeps_job_running(self):
        self.launch()
        self.fake.fail_observe = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.control.tick("build-a")
        self.assertEqual(status(self.root)["jobs"][0]["phase"], "running")
        self.fake.fail_observe = None
        self.fake.workload_state = "succeeded"
        self.assertEqual(self.control.tick("build-a")["outcome"], "succeeded")
        self.assertTrue(verify(self.root, "build-a")["zero_residual_billable_resources"])

    def test_status_refuses_empty_binding_table(self):
        with database(self.root) as db:
            with db:
                db.execute("DELETE FROM binding")
        with self.assertRaisesRegex(Refusal, "ledger_not_initialized"):
            status(self.root)


class CommandTest(unittest.TestCase):
    def test_plan_is_read_only_without_ledger_or_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work, rules = job(), policy()
            for name, value in [("job", work), ("policy", rules), ("samples", samples()),
                                ("approval", approved(work, rules)), ("quote", quote(rules))]:
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            output = subprocess.check_output([
                sys.executable, "-B", "-m", "hetzner_overflow", "--state", str(root / "absent"), "plan",
                str(root / "job"), str(root / "policy"), str(root / "samples"),
                "--approval", str(root / "approval"), "--quote", str(root / "quote"), "--at", str(NOW),
            ])
            self.assertEqual(json.loads(output)["placement"], "offload")
            self.assertFalse((root / "absent").exists())

    def test_cli_lifecycle_and_bound_capacity_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ledger = root / "ledger"
            program = root / "fake"
            work, rules = job(), policy()
            now = int(time.time())
            for name, value in [("job", work), ("policy", rules), ("trusted", samples(now)),
                                ("other", samples(now)), ("other-local", samples(now, cpu=4)),
                                ("approval", approved(work, rules, now)),
                                ("quote", quote(rules, now)), ("baseline", blank())]:
                (root / name).write_text(json.dumps(value), encoding="utf-8")
            (root / "trusted").chmod(0o600)
            program.write_text(f"#!{sys.executable}\n" + textwrap.dedent('''\
                import json, sys
                from pathlib import Path
                root = Path(__file__).parent
                resource = root / 'fake-resources'
                data = json.load(sys.stdin)
                operation = sys.argv[1]
                baseline = json.loads((root / 'baseline').read_text())
                r = data.get('reservation', data)
                if operation == 'prepare':
                    result = dict(quote=json.loads((root / 'quote').read_text()), baseline=baseline)
                else:
                    scope = {k: r[k] for k in ('owner', 'project', 'run_id')}
                    if operation == 'start':
                        ids = dict(baseline, servers=[7], primary_ips=[8], ssh_keys=[9], firewalls=[10])
                        with resource.open('x') as out:
                            json.dump(dict(ids=ids, run_id=r['run_id'], progress=r['reserved_at']), out)
                        result = dict(scope, resources=ids, source_cidr='1.1.1.1/32',
                                      host_key_fingerprint='SHA256:' + 'A' * 43)
                    else:
                        active = json.loads(resource.read_text())
                        assert r['run_id'] == active['run_id']
                        if operation == 'observe':
                            result = dict(scope, state='succeeded', progress_at=active['progress'])
                        else:
                            assert operation == 'retire'
                            resource.unlink()
                            result = dict(scope, fenced=True, ownership_verified=True, inventory_complete=True,
                                          owned=active['ids'], verified_404=active['ids'], post_snapshot=baseline)
                print(json.dumps(dict(result, version=1)))
                '''), encoding="utf-8")
            program.chmod(0o700)

            def command(*args):
                proc = subprocess.run([sys.executable, "-B", "-m", "hetzner_overflow", "--state", str(ledger),
                                       *map(str, args)], capture_output=True, timeout=10, check=False)
                return proc.returncode, json.loads(proc.stdout)

            self.assertEqual(command("init", root / "policy", program, "--capacity", root / "trusted"),
                             (0, {"phase": "initialized"}))

            def run(capacity_path):
                return command("run", root / "job", root / "policy", capacity_path,
                               "--approval", root / "approval", "--quote", root / "quote")

            self.assertEqual(run(root / "other"), (1, {"error": "untrusted_capacity_source"}))
            self.assertEqual(run(root / "other-local"), (1, {"error": "untrusted_capacity_source"}))
            self.assertEqual(command("start", root / "job", root / "policy", root / "other-local",
                                     "--approval", root / "approval", "--quote", root / "quote"),
                             (1, {"error": "untrusted_capacity_source"}))
            (root / "trusted").write_text(json.dumps(samples(now, cpu=4)), encoding="utf-8")
            (root / "trusted").chmod(0o622)
            self.assertEqual(run(root / "trusted"), (1, {"error": "untrusted_capacity_source"}))
            (root / "trusted").chmod(0o600)
            rc, local_result = run(root / "trusted")
            self.assertEqual((rc, local_result["placement"]), (0, "local"))
            (root / "trusted").write_text(json.dumps(samples(now)), encoding="utf-8")
            self.assertFalse((root / "fake-resources").exists())
            rc, result = run(root / "trusted")
            self.assertEqual((rc, result["outcome"]), (0, "succeeded"))
            self.assertFalse((root / "fake-resources").exists())
            rc, proof = command("verify", "build-a")
            self.assertEqual((rc, proof["zero_residual_billable_resources"]), (0, True))

    def test_subprocess_timeout_is_not_a_successful_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "fake"
            program.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n", encoding="utf-8")
            program.chmod(0o700)
            with patch.dict(Adapter.TIMEOUTS, {"start": 0.1}):
                with self.assertRaisesRegex(Refusal, "adapter_timeout"):
                    Adapter(program)("start", {})

    def test_adapter_process_uses_versioned_json_and_strips_inherited_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "fake"
            program.write_text(f"#!{sys.executable}\n"
                               "import os, json, sys\n"
                               "data = json.load(sys.stdin)\n"
                               "assert sys.argv[1] == 'prepare' and data['version'] == 1\n"
                               "assert 'EXAMPLE_SECRET' not in os.environ\n"
                               "print(json.dumps({'version': 1, 'echo': data['project']}))\n", encoding="utf-8")
            program.chmod(0o700)
            with patch.dict("os.environ", {"EXAMPLE_SECRET": "synthetic"}):
                self.assertEqual(Adapter(program)("prepare", {"project": "example"}), {"echo": "example"})


if __name__ == "__main__":
    unittest.main()
