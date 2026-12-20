"""Pure admission policy for a single guarded overflow job."""

import hashlib
import json
import re
from urllib.parse import urlsplit


GUARDS = frozenset({
    "project_exclusive", "complete_inventory", "fenced_launch", "independent_reaper",
    "hard_spend_limit", "pinned_ssh", "ipv4_32_only", "verified_public_downloads", "approval_verified",
})
KINDS = ("servers", "firewalls", "primary_ips", "floating_ips", "volumes",
         "load_balancers", "snapshots", "ssh_keys")
CLEANUP_SECONDS = 300
IDENT = r"[a-z0-9][a-z0-9-]{0,62}"
DIGEST = r"[a-f0-9]{64}"


class Refusal(Exception):
    """A stable, non-sensitive failure reason."""


def require(condition, reason):
    if not condition:
        raise Refusal(reason)


def fields(data, keys, reason):
    require(isinstance(data, dict) and data.keys() == set(keys.split()), reason)


def integer(value, lo=1, hi=2**53 - 1):
    return type(value) is int and lo <= value <= hi


def matches(value, pattern=IDENT):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False)


def digest(data):
    return hashlib.sha256(canonical(data).encode("ascii")).hexdigest()


def check_job(job):
    reason = "invalid_job"
    fields(job, "id owner cpu ram_mib runtime_s idle_s privacy script dependencies", reason)
    require(all(matches(job[k]) for k in ("id", "owner")), reason)
    require(integer(job["cpu"], hi=1024) and integer(job["ram_mib"], hi=2**30), reason)
    require(integer(job["runtime_s"], 60, 7200) and integer(job["idle_s"], 15, job["runtime_s"]), reason)
    require(job["privacy"] in ("public", "private", "unknown"), reason)
    require(isinstance(job["script"], str) and 0 < len(job["script"]) <= 65536, reason)
    require("\x00" not in job["script"] and not re.search(r"[\ud800-\udfff]", job["script"]), reason)
    require(isinstance(job["dependencies"], list) and len(job["dependencies"]) <= 32, reason)
    for dep in job["dependencies"]:
        fields(dep, "url sha256", reason)
        require(isinstance(dep["url"], str) and matches(dep["sha256"], DIGEST), reason)
        url = dep["url"]
        require(len(url) <= 1024 and all(33 <= ord(c) <= 126 for c in url), reason)
        try:
            parts = urlsplit(url)
            valid_url = (parts.scheme == "https" and parts.hostname and parts.username is None
                         and parts.port in (None, 443) and parts.path.startswith("/")
                         and not any(c in url for c in "?#\\"))
        except ValueError:
            valid_url = False
        require(valid_url, reason)


def check_policy(policy):
    reason = "invalid_policy"
    fields(policy, "owner project profile run_micros total_micros", reason)
    require(matches(policy["owner"]) and matches(policy["project"]), reason)
    require(integer(policy["total_micros"]) and integer(policy["run_micros"], hi=policy["total_micros"]), reason)
    profile = policy["profile"]
    fields(profile, "server_type location image cpu ram_mib", reason)
    require(all(matches(profile[k]) for k in ("server_type", "location", "image")), reason)
    require(integer(profile["cpu"], hi=1024) and integer(profile["ram_mib"], hi=2**30), reason)


def capacity(samples, job, now):
    require(isinstance(samples, list) and len(samples) <= 64, "invalid_capacity")
    for sample in samples:
        fields(sample, "at cpu ram_mib host", "invalid_capacity")
        require(integer(sample["at"]) and integer(sample["cpu"], 0, 1024)
                and integer(sample["ram_mib"], 0, 2**30)
                and sample["host"] in ("allow", "defer", "unknown"), "invalid_capacity")
    stamps = [s["at"] for s in samples]
    require(all(a < b for a, b in zip(stamps, stamps[1:])), "invalid_capacity")
    if not stamps or not 0 <= now - stamps[-1] <= 30:
        return "capacity_stale"
    # Use the shortest contiguous trailing window that spans at least 60 seconds.
    start = len(samples) - 1
    while start and stamps[-1] - stamps[start] < 60:
        if stamps[start] - stamps[start - 1] > 45:
            break
        start -= 1
    if stamps[-1] - stamps[start] < 60:
        return "capacity_not_sustained"
    window = samples[start:]
    if any(s["host"] != "allow" for s in window):
        return "host_guard_not_clear"
    fits = [s["cpu"] >= job["cpu"] and s["ram_mib"] >= job["ram_mib"] for s in window]
    if all(fits):
        return "local_capacity_sustained"
    return "capacity_unsettled" if any(fits) else "local_shortfall_sustained"


def check_quote(quote, policy, now):
    reason = "invalid_quote"
    fields(quote, "owner project profile checked_at expires_at hourly_micros guards "
           "project_limit_micros project_remaining_micros", reason)
    require(all(canonical(quote[k]) == canonical(policy[k]) for k in ("owner", "project", "profile")),
            "ownership_mismatch")
    require(all(integer(quote[k]) for k in ("checked_at", "expires_at", "hourly_micros")), reason)
    require(integer(quote["project_limit_micros"]) and quote["project_limit_micros"] == policy["total_micros"],
            "project_limit_mismatch")
    require(integer(quote["project_remaining_micros"], 0, quote["project_limit_micros"]), reason)
    require(0 <= now - quote["checked_at"] <= 30 and now < quote["expires_at"], "quote_stale")
    guards = quote["guards"]
    require(isinstance(guards, list) and all(isinstance(g, str) for g in guards)
            and GUARDS.issubset(guards), "guarded_adapter_unavailable")


def plan(job, policy, samples, approval, quote, now):
    """Return a decision without touching state, devices, clocks, or the network."""
    result = {}

    def decision(place, reason):
        return dict(result, placement=place, reason=reason)

    try:
        check_job(job)
        check_policy(policy)
        require(job["owner"] == policy["owner"], "ownership_mismatch")
        result["input_sha256"] = digest({"job": job, "policy": policy})
        evidence = capacity(samples, job, now)
        if evidence == "local_capacity_sustained":
            return decision("local", evidence)
        require(evidence == "local_shortfall_sustained", evidence)
        require(job["privacy"] != "private", "private_workload")
        require(all(job[k] <= policy["profile"][k] for k in ("cpu", "ram_mib")), "profile_too_small")
        if quote is not None:
            check_quote(quote, policy, now)
            hours = (job["runtime_s"] + CLEANUP_SECONDS + 3599) // 3600
            ceiling = hours * quote["hourly_micros"]
            require(ceiling <= policy["run_micros"], "run_budget_exceeded")
            require(ceiling <= quote["project_remaining_micros"], "project_budget_exhausted")
        if job["privacy"] == "unknown":
            return decision("approval", "privacy_review_required")
        if approval is None:
            return decision("approval", "approval_required")
        fields(approval, "approval_ref input_sha256 expires_at max_micros", "invalid_approval")
        require(matches(approval["approval_ref"]) and matches(approval["input_sha256"], DIGEST)
                and integer(approval["expires_at"])
                and integer(approval["max_micros"]), "invalid_approval")
        if approval["input_sha256"] != result["input_sha256"]:
            return decision("approval", "approved_input_changed")
        if approval["expires_at"] <= now:
            return decision("approval", "approval_expired")
        if quote is None:
            return decision("defer", "quote_required")
        require(ceiling <= approval["max_micros"], "run_budget_exceeded")
        result["reserved_micros"] = ceiling
        return decision("offload", "guarded_overflow")
    except Refusal as exc:
        return decision("defer", str(exc))
