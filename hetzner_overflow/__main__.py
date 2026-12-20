"""Commands for planning, running, and reconciling one-shot Hetzner overflow."""

import argparse
import os
import signal
import sqlite3
import stat
import time
from pathlib import Path

from .control import Adapter, Controller, database, decode, initialize, status, verify
from .policy import Refusal, canonical, plan, require


def read_input(path, *, trusted_capacity=False):
    if path is None:
        return None

    def opener(name, flags):
        return os.open(name, flags | os.O_NONBLOCK | (os.O_NOFOLLOW if trusted_capacity else 0))

    try:
        with open(path, "rb", opener=opener) as handle:
            info = os.fstat(handle.fileno())
            require(stat.S_ISREG(info.st_mode), "invalid_input_file")
            if trusted_capacity:
                require(info.st_uid in (0, os.getuid()) and not info.st_mode & 0o022,
                        "untrusted_capacity_source")
            data = handle.read(1024 * 1024 + 1)
        require(len(data) <= 1024 * 1024, "input_too_large")
        return decode(data)
    except (OSError, ValueError, RecursionError):
        raise Refusal("invalid_input_file") from None


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--state", type=Path, help="private project ledger directory (or OVERFLOW_STATE)")
    commands = cli.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="read job state, deadlines and remaining budget")
    init = commands.add_parser("init", help="create a new private project ledger, without cloud calls")
    init.add_argument("policy", type=Path)
    init.add_argument("adapter", type=Path, help="absolute path to a trusted v1 adapter")
    init.add_argument("--capacity", type=Path, required=True, help="bind the trusted host-evidence file")
    for name in ("plan", "start", "run"):
        cmd = commands.add_parser(name)
        cmd.add_argument("job", type=Path)
        cmd.add_argument("policy", type=Path)
        cmd.add_argument("capacity", type=Path)
        cmd.add_argument("--approval", type=Path)
        cmd.add_argument("--quote", type=Path)
        if name == "plan":
            cmd.add_argument("--at", type=int, help="evaluate at this Unix timestamp instead of now")
    for name in ("tick", "watch", "cleanup", "reconcile", "verify"):
        commands.add_parser(name).add_argument("job_id")
    return cli


def watch(controller, job_id):
    while True:
        result = controller.tick(job_id)
        if result["phase"] != "running":
            return result
        time.sleep(max(0, min(5, result["deadline"] - controller.now())))


def execute(args):
    command = args.command
    if command in ("plan", "start", "run"):
        job, policy = read_input(args.job), read_input(args.policy)
        approval, quote = read_input(args.approval), read_input(args.quote)
        now = args.at if command == "plan" and args.at is not None else int(time.time())
        proposal = plan(job, policy, read_input(args.capacity), approval, quote, now)
        if command == "plan" or proposal["placement"] != "offload":
            return proposal, int(command != "plan" and proposal["placement"] != "local")
    root = args.state
    if root is None and os.environ.get("OVERFLOW_STATE"):
        root = Path(os.environ["OVERFLOW_STATE"])
    require(root is not None and root.is_absolute(), "absolute_state_required")
    if command == "status":
        return status(root), 0
    if command == "verify":
        return verify(root, args.job_id), 0
    if command == "init":
        capacity_path = args.capacity.resolve(strict=True)
        read_input(capacity_path, trusted_capacity=True)
        initialize(root, read_input(args.policy), Adapter(args.adapter).path, capacity_path)
        return {"phase": "initialized"}, 0
    with database(root) as db:
        row = db.execute("SELECT value FROM binding").fetchone()
        require(row is not None, "ledger_not_initialized")
        binding = decode(row["value"])
    controller = Controller(root, Adapter(Path(binding["adapter"])))
    if command in ("start", "run"):
        capacity_path = Path(binding["capacity_path"])
        require(args.capacity.resolve(strict=True) == capacity_path, "untrusted_capacity_source")
        result = controller.launch(job, policy, lambda: read_input(capacity_path, trusted_capacity=True), approval, quote)
        if "placement" in result:
            return result, int(result["placement"] != "local")
        if command == "start":
            return result, 0
        result = watch(controller, job["id"])
    elif command == "watch":
        result = watch(controller, args.job_id)
    elif command == "tick":
        result = controller.tick(args.job_id)
        return result, int(result["phase"] not in ("running", "closed"))
    else:
        return controller.cleanup(args.job_id, reconcile=command == "reconcile"), 0
    return result, int(result["phase"] != "closed" or result["outcome"] != "succeeded")


def main():
    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        response, code = execute(parser().parse_args())
    except Refusal as exc:
        response, code = {"error": str(exc)}, 1
    except FileExistsError:
        response, code = {"error": "ledger_path_exists"}, 1
    except (OSError, sqlite3.Error):
        response, code = {"error": "adapter_or_ledger_unavailable"}, 1
    except KeyboardInterrupt:
        response, code = {"error": "interrupted"}, 130
    finally:
        signal.signal(signal.SIGTERM, previous)
    print(canonical(response), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
