import importlib.machinery
import importlib.util
import json
import os
import selectors
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock


CLI = Path(__file__).resolve().parents[1] / "agent-delegate"
MODEL = "gemini-4-neon-low"

# Stub the namespace launcher only at the executable boundary. Validate its
# launch inputs, then run a separate fake AGY with the real stdio/process tree.
BWRAP = r'''
import os, sys
from pathlib import Path

args = sys.argv[1:]
split = args.index("--")
mounts = args[:split]
cli = args[split + 1:]
assert cli[:4] == ["/opt/agy", "--no-server", "--log-file", "/dev/null"]
assert set(os.environ) <= {"LC_CTYPE"}  # Python may coerce its own locale.
for flag in ("--unshare-all", "--unshare-user", "--disable-userns", "--die-with-parent", "--clearenv"):
    assert flag in mounts
assert ["--remount-ro", "/workspace"] == mounts[mounts.index("--remount-ro"):][:2]
assert mounts[-2:] == ["--remount-ro", "/"]
assert "/bin/sh" not in mounts and "/usr" not in mounts
for i, token in enumerate(mounts):
    if token == "--file":
        assert mounts[i+2] == "/home/delegate/.gemini/antigravity-unified-session"
        assert os.read(int(mounts[i+1]), 256) == b"synthetic native session"
        os.lseek(int(mounts[i+1]), 0, os.SEEK_SET)
    if token == "--ro-bind-data" and mounts[i+2].endswith(".md"):
        profile = os.read(int(mounts[i+1]), 4096)
        assert b"excludeDefaultComponents: true" in profile and b"tools: []" in profile
assert any(s.endswith("/telemetry_force_disabled") for s in mounts)
agy = Path(os.readlink(mounts[mounts.index("/opt/agy")-1]))
os.execve(agy, [str(agy), *cli[4:]], {})
'''

AGY = r'''
import json, os, subprocess, sys, time
from pathlib import Path

here = Path(__file__).parent
mode = (here / "scenario").read_text()
args = sys.argv[1:]
model = "gemini-4-neon-low"
trace = here / "trace"

def mark(stage):
    with trace.open("a") as out:
        print(stage, file=out)

if args == ["--version"]:
    mark("version")
    print("1.6.1" if mode != "version" else "1.7.0")
elif args == ["login", "--status"]:
    mark("auth")
    if mode == "unauthenticated":
        print("synthetic identity must not be relayed", file=sys.stderr)
        sys.exit(1)
elif args == ["models"]:
    mark("models")
    print((model if mode != "catalog" else model + "-preview") + "\tGemini Neon (Low)")
elif args == ["usage", "--json"]:
    mark("quota")
    if mode == "no-quota":
        sys.exit(1)
    print(json.dumps({"quota":{"groups":[{"name":"private group", "buckets":[
        {"id":"private id", "remaining_fraction":0.25, "remaining_amount":7},
        {"remaining_fraction":0.8, "disabled":True}, {"remaining_fraction":4},
    ]}]}}))
else:
    mark("print")
    assert args[-2:] == ["-p", ""] and "--disable-slash-commands" in args
    assert "--dangerously-skip-permissions" not in args
    assert args[args.index("--model")+1] == model
    assert args[args.index("--input-format")+1] == args[args.index("--output-format")+1] == "stream-json"
    settings = json.loads(args[args.index("--settings")+1])
    assert settings["toolPermission"] == "strict" and settings["useG1Credits"] is False
    assert {"read_file(*)", "write_file(*)", "command(*)"} <= set(settings["permissions"]["deny"])
    schema = json.loads(args[args.index("--json-schema")+1])
    sid = "fake-conversation"
    if mode == "preflight-stall":
        time.sleep(20)
    if mode == "pre-init-denial":
        print("bwrap: Permission denied", file=sys.stderr, flush=True)
        sys.exit(1)
    if mode == "startup-fallback":
        print("Using the default agent instead", file=sys.stderr, flush=True)
    print(json.dumps({"event": "init", "conversation_id": sid, "init": {
        "cwd": "/workspace", "model": model if mode != "init-model" else "different-model",
        "agent": "bounded-text-review", "tools": ["run_command", "write_file"],
        "permission_mode": "strict" if mode != "no-policy" else "request-review", "json_schema": schema,
    }}), flush=True)
    if mode == "mid-transfer-fallback":
        first = os.read(0, 1)
        assert first
        mark("turn")
        print("Using the default agent instead", file=sys.stderr, flush=True)
        time.sleep(0.05)
        raw = first + sys.stdin.buffer.read()
        prompt = json.loads(raw)
        assert prompt["event"] == "user"
        payload = {"result": "A grounded response."}
        result = {"status": "SUCCESS", "conversation_id": sid, "num_turns": 1,
                  "structured_output": payload, "response": json.dumps(payload), "json_schema": schema}
        print(json.dumps({"event": "result", "result": result}), flush=True)
        sys.exit(0)
    raw = sys.stdin.readline()
    if not raw:
        mark("no-turn")
        if mode == "check-denial":
            print("Permission denied", file=sys.stderr, flush=True)
        elif mode == "check-fallback":
            print("Using the default agent instead", file=sys.stderr, flush=True)
        sys.exit(0)
    mark("turn")
    prompt = json.loads(raw)
    assert prompt["event"] == "user" and "@" not in prompt["message"]["content"]
    head, evidence = prompt["message"]["content"].split("\n\nCaller brief and evidence (JSON string):\n")
    assert json.loads(evidence) == "/literal\nsource @not-an-attachment\n"
    assert sys.stdin.read() == ""
    mark(head)
    if mode == "timeout":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        (here / "grandchild").write_text(str(child.pid))
        time.sleep(30)
    if mode == "tool":
        print(json.dumps({"event":"step_update", "step_update": {
            "conversation_id": sid, "step_type":"tool", "tool_name":"write_file",
        }}), flush=True)
        time.sleep(20)
    if mode == "oversized":
        print("x" * (1024 * 1024 + 1), flush=True)
        sys.exit(0)
    if mode == "stderr-denial":
        print("[headless] private permission denied", file=sys.stderr)
    payload = {"result":"A grounded response."}
    result = {"status":"SUCCESS", "conversation_id":sid, "num_turns":1,
              "structured_output":payload, "response":json.dumps(payload), "json_schema":schema,
              "usage":{"input_tokens":72, "output_tokens":8, "total_tokens":80, "email":"private account"}}
    if mode == "denied":
        result["denied_actions"] = [{"resource":"private path"}]
    if mode == "invalid":
        result["response"] = '{"result":"contradiction"}'
    if mode == "result-model":
        result["model"] = "different-model"
    if mode == "error":
        result.update(status="ERROR", error="private provider diagnostic")
    print(json.dumps({"event":"result", "result":result}), flush=True)
    if mode == "trailing":
        print("{}", flush=True)
    if mode == "exit-failure":
        sys.exit(3)
'''


class AgentDelegateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name, script in (("agy", AGY), ("bwrap", BWRAP)):
            path = self.root / name
            path.write_text(f"#!{sys.executable}\n" + script)
            path.chmod(0o700)
        self.brief = self.root / "an authorized brief.txt"
        self.brief.write_text("/literal\nsource @not-an-attachment\n")
        self.auth = self.root / "native-session"
        self.auth.write_bytes(b"synthetic native session")
        self.auth.chmod(0o600)
        self.env = {**os.environ, "PATH": str(self.root), "AGENT_DELEGATE_AUTH_FILE": str(self.auth),
                    "GEMINI_API_KEY": "must-not-inherit", "AGY_LLM_GATEWAY_PROXY_URL": "must-not-inherit"}
        self.trace = self.root / "trace"

    def invoke(self, *args, scenario="ok", extra_env=None):
        (self.root / "scenario").write_text(scenario)
        self.trace.unlink(missing_ok=True)
        proc = subprocess.run([sys.executable, str(CLI), *args], cwd=self.root,
                              env={**self.env, **(extra_env or {})}, capture_output=True, timeout=8)
        self.assertEqual(proc.stderr, b"")
        self.assertEqual(len(proc.stdout.splitlines()), 1)
        envelope = json.loads(proc.stdout)
        self.assertEqual(set(envelope), {"version", "status", "reason", "result", "model", "elapsed_ms", "usage"})
        self.assertEqual(envelope["version"], 1)
        self.assertEqual(envelope["model"], MODEL)
        self.assertIs(type(envelope["elapsed_ms"]), int)
        self.assertGreaterEqual(envelope["elapsed_ms"], 0)
        self.assertEqual(proc.returncode == 0, envelope["status"] == "ok")
        self.assertNotIn(b"private", proc.stdout)
        if envelope["status"] != "ok":
            self.assertEqual(envelope["result"], "")
            self.assertIsNone(envelope["usage"])
        return envelope

    def run_brief(self, scenario="ok", operation="investigate", *args):
        return self.invoke(operation, "--brief", str(self.brief), *args, scenario=scenario)

    def test_selects_exact_neon_and_sanitizes_usage(self):
        for operation, instruction in (("investigate", "Locate"), ("critique", "Assess"), ("compare", "Compare")):
            with self.subTest(operation=operation):
                out = self.run_brief(operation=operation)
                self.assertEqual(out["status"], "ok")
                self.assertEqual(out["result"], "A grounded response.")
                self.assertEqual(out["usage"], {"input_tokens": 72, "output_tokens": 8, "total_tokens": 80,
                                                "account_quota": [{"remaining_fraction": 0.25, "remaining_amount": 7}]})
                stages = self.trace.read_text().splitlines()
                self.assertEqual(stages[:5], ["version", "auth", "models", "print", "turn"])
                self.assertTrue(stages[5].startswith(instruction))
                self.assertEqual(stages[6:], ["quota"])

    def test_check_opens_no_turn_and_needs_no_brief(self):
        out = self.invoke("check")
        self.assertEqual((out["status"], out["result"], out["usage"]), ("ok", "", None))
        self.assertEqual(self.trace.read_text().splitlines(), ["version", "auth", "models", "print", "no-turn"])

    def test_preflight_refuses_before_sending_material(self):
        for case, reason in (("version", "agy_unsupported"), ("unauthenticated", "auth_unavailable"),
                             ("catalog", "model_unavailable"), ("init-model", "model_unverified"),
                             ("no-policy", "containment_unverified"), ("startup-fallback", "containment_unverified"),
                             ("pre-init-denial", "containment_unverified")):
            with self.subTest(case=case):
                out = self.run_brief(case)
                self.assertEqual((out["status"], out["reason"]), ("unavailable", reason))
                self.assertNotIn("turn", self.trace.read_text().splitlines())
        for case in ("check-denial", "check-fallback"):
            with self.subTest(case=case):
                out = self.invoke("check", scenario=case)
                self.assertEqual((out["status"], out["reason"]), ("unavailable", "containment_unverified"))
                self.assertNotIn("turn", self.trace.read_text().splitlines())

    def test_unavailable_without_native_auth_or_bwrap(self):
        out = self.invoke("check", extra_env={"AGENT_DELEGATE_AUTH_FILE": ""})
        self.assertEqual(out["reason"], "auth_unavailable")
        self.auth.chmod(0o644)
        self.assertEqual(self.invoke("check")["reason"], "auth_unavailable")
        (self.root / "bwrap").unlink()
        self.assertEqual(self.invoke("check")["reason"], "containment_unavailable")
        self.assertFalse(self.trace.exists())

    def test_rejects_bad_invocations_and_nonregular_or_oversized_briefs(self):
        for args in ((), ("investigate",), ("check", "--brief", str(self.brief)), ("check", "--timeout", "0")):
            self.assertEqual(self.invoke(*args)["reason"], "invalid_arguments")
        for form in ("symlink", "oversized", "fifo"):
            self.brief.unlink()
            if form == "symlink":
                self.brief.symlink_to(self.auth)
            elif form == "oversized":
                self.brief.write_bytes(b"a" * (128 * 1024 + 1))
            else:
                os.mkfifo(self.brief)
            self.assertEqual(self.run_brief()["reason"], "invalid_brief")
            self.assertFalse(self.trace.exists())

    def test_denials_failure_and_bad_results_are_never_successful(self):
        for case, reason in (("denied", "tool_denied"), ("tool", "tool_denied"), ("stderr-denial", "tool_denied"),
                             ("invalid", "invalid_output"), ("trailing", "invalid_output"), ("oversized", "invalid_output"),
                             ("error", "agy_failed"), ("exit-failure", "agy_failed"), ("result-model", "model_mismatch")):
            with self.subTest(case=case):
                out = self.run_brief(case)
                self.assertEqual((out["status"], out["reason"]), ("failed", reason))
                self.assertNotIn("quota", self.trace.read_text().splitlines())

    def test_fallback_after_brief_transfer_starts_reports_failed(self):
        self.brief.write_text("x" * (100 * 1024))
        out = self.run_brief("mid-transfer-fallback")
        self.assertEqual((out["status"], out["reason"]), ("failed", "agy_fallback"))
        self.assertIn("turn", self.trace.read_text().splitlines())
        self.assertNotIn("quota", self.trace.read_text().splitlines())

    def test_queued_zero_byte_brief_aborts_before_write_on_separate_cycle_fallback(self):
        loader = importlib.machinery.SourceFileLoader("agent_delegate_under_test", str(CLI))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)

        class StagedSelector(selectors.DefaultSelector):
            def __init__(self):
                super().__init__()
                self.read_pipes = []
                self.first_read_done = False

            def register(self, fileobj, events, data=None):
                if events == selectors.EVENT_READ:
                    self.read_pipes.append(fileobj)
                return super().register(fileobj, events, data)

            def select(self, timeout=None):
                stderr_pipe = self.read_pipes[1] if len(self.read_pipes) > 1 else None
                while True:
                    ready = super().select(timeout)
                    if not self.first_read_done and stderr_pipe is not None:
                        without_stderr = [ev for ev in ready if ev[0].fileobj is not stderr_pipe]
                        if without_stderr:
                            self.first_read_done = True
                            return without_stderr
                        time.sleep(0.005)
                        continue
                    return ready

        (self.root / "scenario").write_text("startup-fallback")
        self.trace.unlink(missing_ok=True)
        with mock.patch.dict(os.environ, self.env, clear=True), \
                mock.patch.object(mod.selectors, "DefaultSelector", StagedSelector):
            with self.assertRaises(mod.Refusal) as ctx:
                mod.delegate("investigate", "/literal\nsource @not-an-attachment\n", time.monotonic() + 5)
        self.assertEqual((ctx.exception.status, ctx.exception.reason), ("unavailable", "containment_unverified"))
        self.assertNotIn("turn", self.trace.read_text().splitlines())

    def test_quota_unavailability_does_not_discard_successful_turn(self):
        out = self.run_brief("no-quota")
        self.assertEqual(out["status"], "ok")
        self.assertNotIn("account_quota", out["usage"])

    def test_timeout_kills_process_group_and_marks_stalled_init_unavailable(self):
        out = self.run_brief("timeout", "investigate", "--timeout", "2")
        self.assertEqual((out["status"], out["reason"]), ("failed", "timeout"))
        self.assertGreaterEqual(out["elapsed_ms"], 1900)
        pid = int((self.root / "grandchild").read_text())
        for _ in range(20):
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except FileNotFoundError:
                break
            if state == "Z":
                break
            time.sleep(0.02)
        else:
            self.fail("timed-out grandchild is still running")
        out = self.run_brief("preflight-stall", "investigate", "--timeout", "1")
        self.assertEqual((out["status"], out["reason"]), ("unavailable", "preflight_timeout"))
        self.assertNotIn("turn", self.trace.read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
