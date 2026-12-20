"""Durable guard and recovery for a fenced overflow adapter."""

import fcntl
import ipaddress
import json
import os
import signal
import sqlite3
import stat
import subprocess
import time
import uuid
from contextlib import contextmanager

from .policy import (CLEANUP_SECONDS, KINDS, Refusal, canonical, check_policy, fields,
                     integer, matches, plan, require)


class Adapter:
    """One trusted, versioned JSON process, not a local workload driver."""

    TIMEOUTS = {"prepare": 20, "start": 240, "observe": 15, "retire": 120}

    def __init__(self, path):
        require(path.is_absolute(), "adapter_path_not_absolute")
        self.path = str(path.resolve(strict=True))
        info = os.stat(self.path)
        require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022
                and info.st_uid in (0, os.getuid()) and os.access(self.path, os.X_OK),
                "untrusted_adapter_path")

    def __call__(self, action, payload):
        timeout = self.TIMEOUTS[action]
        message = canonical({"version": 1, **payload}).encode("ascii")
        try:
            with subprocess.Popen([self.path, action], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env={"PATH": os.defpath, "LANG": "C"},
                                  cwd="/", start_new_session=True) as proc:
                try:
                    output, _ = proc.communicate(message, timeout=timeout)
                except BaseException:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    raise
                require(proc.returncode == 0 and len(output) <= 1024 * 1024, "adapter_failed")
            value = decode(output)
            require(isinstance(value, dict) and type(value.get("version")) is int
                    and value.pop("version") == 1, "adapter_protocol_error")
            return value
        except subprocess.TimeoutExpired:
            raise Refusal("adapter_timeout") from None
        except (OSError, ValueError, RecursionError):
            raise Refusal("adapter_protocol_error") from None


def decode(payload):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    def invalid(_value):
        raise ValueError("non-finite number")

    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    return json.loads(payload, object_pairs_hook=unique, parse_constant=invalid)


def initialize(root, policy, adapter_path, capacity_path):
    check_policy(policy)
    root.mkdir(mode=0o700)  # Existing paths never reset a budget or drop a reservation.
    os.close(os.open(root / "ledger.sqlite3", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    with database(root) as db:
        db.executescript("""
            CREATE TABLE binding (value TEXT NOT NULL);
            CREATE TABLE runs (
                job_id TEXT PRIMARY KEY, run_id TEXT UNIQUE NOT NULL,
                reservation TEXT NOT NULL, cost INTEGER NOT NULL,
                phase TEXT NOT NULL, reason TEXT NOT NULL, outcome TEXT,
                manifest TEXT, progress INTEGER, receipt TEXT
            );
        """)
        with db:
            db.execute("INSERT INTO binding VALUES (?)", (canonical({
                **binding(policy, adapter_path), "capacity_path": str(capacity_path),
            }),))
    # Sync both the new ledger entry and the parent entry for its directory.
    for directory in (root, root.parent):
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def binding(policy, adapter_path):
    return {**{k: policy[k] for k in ("owner", "project", "total_micros")}, "adapter": adapter_path}


@contextmanager
def database(root, *, read_only=False):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700, "insecure_state_directory")
        if not read_only:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refusal("controller_busy") from None
        path = root / "ledger.sqlite3"
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True, timeout=1)
        try:
            db.row_factory = sqlite3.Row
            if not read_only:
                db.execute("PRAGMA synchronous=EXTRA")
            yield db
        finally:
            db.close()
    finally:
        os.close(fd)


def baseline(value):
    reason = "invalid_baseline"
    fields(value, " ".join(KINDS), reason)
    for items in value.values():
        require(isinstance(items, list), reason)
        previous = 0
        for record in items:
            require(isinstance(record, dict) and set(record) in ({"id", "name"}, {"id", "name", "labels"}), reason)
            require(integer(record["id"]) and record["id"] > previous, reason)
            require(record["name"] is None or isinstance(record["name"], str), reason)
            labels = record.get("labels", {})
            require(isinstance(labels, dict) and all(isinstance(v, str) for v in labels.values()), reason)
            previous = record["id"]
    return value


def inventory(value, pre):
    reason = "invalid_resource_inventory"
    fields(value, " ".join(KINDS), reason)
    for kind, ids in value.items():
        require(isinstance(ids, list) and all(integer(i) for i in ids) and sorted(set(ids)) == ids, reason)
        require(not set(ids).intersection(record["id"] for record in pre[kind]), "ownership_mismatch")
    return value


def scope(reply, reservation):
    require(all(reply[k] == reservation[k] for k in ("owner", "project", "run_id")), "ownership_mismatch")


def checked_manifest(reply, reservation):
    reason = "invalid_manifest"
    fields(reply, "owner project run_id resources source_cidr host_key_fingerprint", reason)
    scope(reply, reservation)
    ids = inventory(reply["resources"], reservation["baseline"])
    for kind in KINDS:
        expected = (1, 2) if kind == "primary_ips" else (1,) if kind in ("servers", "firewalls", "ssh_keys") else (0,)
        require(len(ids[kind]) in expected, reason)
    source = reply["source_cidr"]
    require(isinstance(source, str) and source.endswith("/32"), reason)
    try:
        addr = ipaddress.IPv4Address(source[:-3])
    except ValueError:
        raise Refusal(reason) from None
    require(addr.is_global and not addr.is_multicast and not addr.is_reserved, reason)
    require(matches(reply["host_key_fingerprint"], r"SHA256:[A-Za-z0-9+/]{43}"), reason)
    return reply


def verified_receipt(reply, reservation, manifest):
    reason = "cleanup_unverified"
    fields(reply, "owner project run_id fenced ownership_verified inventory_complete owned verified_404 post_snapshot", reason)
    scope(reply, reservation)
    require(all(reply[k] is True for k in ("fenced", "ownership_verified", "inventory_complete")), reason)
    pre = reservation["baseline"]
    owned = inventory(reply["owned"], pre)
    gone = inventory(reply["verified_404"], pre)
    require(owned == gone, reason)
    if manifest:
        require(all(set(ids) <= set(gone[kind]) for kind, ids in manifest["resources"].items()), reason)
    require(baseline(reply["post_snapshot"]) == pre, "cleanup_baseline_drift")
    return dict(reply, zero_residual_billable_resources=True)


class Controller:
    def __init__(self, root, adapter, clock=time.time):
        self.root, self.adapter, self.clock = root, adapter, clock

    def now(self):
        return int(self.clock())

    def _bound(self, db, policy=None, reservation=None):
        row = db.execute("SELECT value FROM binding").fetchone()
        require(row is not None, "ledger_not_initialized")
        value = decode(row["value"])
        require(value["adapter"] == self.adapter.path, "ownership_mismatch")
        if policy is not None:
            require(all(value[k] == v for k, v in binding(policy, self.adapter.path).items()), "ownership_mismatch")
        if reservation is not None:
            require(all(value[k] == reservation[k] for k in ("project", "owner")), "ownership_mismatch")

    def launch(self, job, policy, samples, approval, quote):
        """The only create path. samples() rereads trusted host evidence."""
        result = plan(job, policy, samples(), approval, quote, self.now())
        if result["placement"] != "offload":
            return result
        with database(self.root) as db:
            self._bound(db, policy=policy)
            result = plan(job, policy, samples(), approval, quote, self.now())
            if result["placement"] != "offload":
                return result
            require(db.execute("SELECT 1 FROM runs WHERE job_id = ?", (job["id"],)).fetchone() is None, "duplicate_job")
            require(db.execute("SELECT 1 FROM runs WHERE phase != 'closed'").fetchone() is None, "project_slot_reserved")
            spent = db.execute("SELECT COALESCE(SUM(cost), 0) FROM runs").fetchone()[0]
            require(result["reserved_micros"] <= policy["total_micros"] - spent, "project_budget_exhausted")
            prepared = self.adapter("prepare", {"policy": policy, "approval": approval})
            fields(prepared, "quote baseline", "adapter_protocol_error")
            pre = baseline(prepared["baseline"])
            measured = samples()
            now = self.now()
            checked = plan(job, policy, measured, approval, prepared["quote"], now)
            if checked["placement"] != "offload":
                return checked
            cost = checked["reserved_micros"]
            require(cost <= result["reserved_micros"], "quote_price_increased")
            start_by = min(approval["expires_at"], prepared["quote"]["expires_at"],
                           prepared["quote"]["checked_at"] + 31, measured[-1]["at"] + 31)
            reservation = {
                **{k: policy[k] for k in ("project", "owner", "profile")},
                "run_id": uuid.uuid4().hex, "job": job, "policy": policy, "approval": approval,
                "input_sha256": checked["input_sha256"],
                "reserved_at": now, "start_by": start_by, "deadline": now + job["runtime_s"],
                "cleanup_by": now + job["runtime_s"] + CLEANUP_SECONDS, "max_micros": cost,
                "project_limit_micros": policy["total_micros"], "baseline": pre,
            }
            # Commit and sync BEFORE the first operation that can create anything.
            with db:
                db.execute("INSERT INTO runs (job_id, run_id, reservation, cost, phase, reason) VALUES (?,?,?,?,?,?)",
                           (job["id"], reservation["run_id"], canonical(reservation), cost, "starting", "launch_pending"))
            try:
                require(self.now() < start_by, "start_window_elapsed")
                manifest = checked_manifest(self.adapter("start", {"reservation": reservation}), reservation)
                with db:
                    db.execute("UPDATE runs SET phase='running', manifest=?, progress=?, reason='ready' WHERE job_id=?",
                               (canonical(manifest), min(self.now(), reservation["deadline"]), job["id"]))
            except (Refusal, KeyboardInterrupt) as exc:
                quarantine(db, job["id"], exc)
                raise
            return view(row_for(db, job["id"]))

    def tick(self, job_id):
        with database(self.root) as db:
            row = row_for(db, job_id)
            if row["phase"] != "running":
                return view(row)
            reservation = decode(row["reservation"])
            self._bound(db, reservation=reservation)
            now = self.now()
            if now >= reservation["deadline"]:
                return self._retire(db, row, "deadline", "timed_out")
            try:
                observed = self.adapter("observe", identity(reservation))
                fields(observed, "owner project run_id state progress_at", "invalid_observation")
                scope(observed, reservation)
                now = self.now()
                require(observed["state"] in ("working", "succeeded", "failed"), "invalid_observation")
                progress = observed["progress_at"]
                require(integer(progress, reservation["reserved_at"], min(now, reservation["deadline"])), "invalid_observation")
                # Adapter-side progress begins at reservation, while the idle grace
                # for a first observation begins at readiness.
                progress = max(row["progress"], progress)
            except (Refusal, KeyboardInterrupt) as exc:
                quarantine(db, job_id, exc)
                raise
            if now >= reservation["deadline"]:
                return self._retire(db, row, "deadline", "timed_out")
            if observed["state"] != "working":
                return self._retire(db, row, "workload_finished", observed["state"])
            if now - progress >= reservation["job"]["idle_s"]:
                return self._retire(db, row, "idle_limit", "idle")
            with db:
                db.execute("UPDATE runs SET progress=? WHERE job_id=?", (progress, job_id))
            return view(row_for(db, job_id))

    def cleanup(self, job_id, reconcile=False):
        with database(self.root) as db:
            row = row_for(db, job_id)
            if row["phase"] == "closed":
                return view(row)
            self._bound(db, reservation=decode(row["reservation"]))
            require(not reconcile or row["phase"] != "running", "job_still_running")
            return self._retire(db, row, "reconciled" if reconcile else "cleanup_requested",
                                row["outcome"] or ("uncertain" if row["phase"] != "running" else "cancelled"))

    def _retire(self, db, row, reason, outcome):
        job_id = row["job_id"]
        reservation = decode(row["reservation"])
        manifest = decode(row["manifest"]) if row["manifest"] else None
        with db:
            db.execute("UPDATE runs SET phase='retiring', reason=?, outcome=? WHERE job_id=?", (reason, outcome, job_id))
        try:
            reply = self.adapter("retire", {"reservation": {k: v for k, v in reservation.items()
                                                            if k not in ("job", "policy", "approval")},
                                            "manifest": manifest})
            receipt = verified_receipt(reply, reservation, manifest)
            with db:
                db.execute("UPDATE runs SET phase='closed', receipt=? WHERE job_id=?", (canonical(receipt), job_id))
        except (Refusal, KeyboardInterrupt) as exc:
            quarantine(db, job_id, exc)
            raise
        return view(row_for(db, job_id))


def quarantine(db, job_id, exc):
    # Do not reopen an already committed verified cleanup after a late signal.
    with db:
        db.execute("UPDATE runs SET phase='uncertain', reason=? WHERE job_id=? AND phase!='closed'",
                   (str(exc) if isinstance(exc, Refusal) else "interrupted", job_id))


def identity(reservation):
    return {k: reservation[k] for k in ("project", "owner", "run_id")}


def row_for(db, job_id):
    row = db.execute("SELECT * FROM runs WHERE job_id=?", (job_id,)).fetchone()
    require(row is not None, "unknown_job")
    return row


def view(row):
    reservation = decode(row["reservation"])
    return {**{k: row[k] for k in ("job_id", "run_id", "phase", "reason", "outcome")},
            "deadline": reservation["deadline"], "cleanup_by": reservation["cleanup_by"],
            "reserved_micros": row["cost"], "progress_at": row["progress"]}


def status(root):
    with database(root, read_only=True) as db:
        limit = decode(db.execute("SELECT value FROM binding").fetchone()["value"])["total_micros"]
        rows = list(db.execute("SELECT * FROM runs ORDER BY rowid"))
        return {"remaining_micros": limit - sum(row["cost"] for row in rows), "jobs": [view(row) for row in rows]}


def verify(root, job_id):
    with database(root, read_only=True) as db:
        row = row_for(db, job_id)
        require(row["phase"] == "closed", "cleanup_unverified")
        receipt = decode(row["receipt"])
        require(receipt.pop("zero_residual_billable_resources", None) is True, "cleanup_unverified")
        verified_receipt(receipt, decode(row["reservation"]), decode(row["manifest"]) if row["manifest"] else None)
        return dict(view(row), zero_residual_billable_resources=True)
