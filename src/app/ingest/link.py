"""Record linking across sources by job, B/L and container number (pure functions)."""
from __future__ import annotations

from collections import defaultdict


def match_parties(jobs: list[dict], parties: list[dict], tracker: list[dict]) -> list[dict]:
    """Set job['party_id'].

    The job list truncates customer names, so: (1) use the full name from the
    tracker row for the same job if it matches a party exactly; (2) otherwise a
    unique case-insensitive prefix match on the truncated name. Ambiguous or
    missing matches stay None and are reported.
    """
    issues = []
    by_name = {p["name"].lower(): p["party_id"] for p in parties}
    tracker_names = {t["job_no"]: t["customer_name"] for t in tracker if t["job_no"] and t["customer_name"]}
    for j in jobs:
        full = (tracker_names.get(j["job_no"]) or "").lower()
        pid = by_name.get(full)
        if not pid:
            raw = j["customer_name_raw"].lower()
            cands = [p["party_id"] for p in parties if p["name"].lower().startswith(raw)]
            pid = cands[0] if len(cands) == 1 else None
            if len(cands) != 1:
                issues.append({"source": "link/party", "ref": j["job_no"],
                               "issue": f"{len(cands)} party matches for customer name"})
        j["party_id"] = pid
    return issues


def build_indexes(jobs: list[dict], containers: list[dict]):
    bl_to_jobs, cntr_to_jobs = defaultdict(set), defaultdict(set)
    for j in jobs:
        if j["bl_no"]:
            bl_to_jobs[j["bl_no"]].add(j["job_no"])
    for c in containers:
        cntr_to_jobs[c["container_no"]].add(c["job_no"])
    return bl_to_jobs, cntr_to_jobs


def resolve_ref(ref_type: str, value: str, job_set: set, bl_to_jobs, cntr_to_jobs) -> set[str]:
    if ref_type == "job":
        return {value} if value in job_set else set()
    if ref_type == "bl":
        return set(bl_to_jobs.get(value, ()))
    return set(cntr_to_jobs.get(value, ()))


def link_emails(emails: list[dict], jobs: list[dict], containers: list[dict]):
    """Return (links, issues). links: dicts with email file_name, ref_type, ref_value, job_no."""
    job_set = {j["job_no"] for j in jobs}
    bl_idx, cn_idx = build_indexes(jobs, containers)
    links, issues = [], []
    for e in emails:
        resolved, unresolved = set(), []
        for ref_type, values in e["refs"].items():
            for v in values:
                hits = resolve_ref(ref_type, v, job_set, bl_idx, cn_idx)
                if len(hits) > 1:
                    issues.append({"source": "link/email", "ref": e["file_name"],
                                   "issue": f"{ref_type} {v} matches several jobs {sorted(hits)}"})
                if not hits:
                    unresolved.append(f"{ref_type} {v}")
                resolved |= hits
                for job in sorted(hits) or [None]:
                    links.append({"file_name": e["file_name"], "ref_type": ref_type,
                                  "ref_value": v, "job_no": job})
        # Unknown references are never guessed; other references in the same
        # email are reported so staff can see the likely job.
        for u in unresolved:
            hint = f"; other refs point to {sorted(resolved)}" if resolved else "; no other refs"
            issues.append({"source": "link/email", "ref": e["file_name"],
                           "issue": f"{u} not found in job system{hint}"})
        conflict = len(resolved) > 1 or bool(unresolved and resolved)
        for l in links:
            if l["file_name"] == e["file_name"]:
                l["conflict"] = conflict
        if len(resolved) > 1:
            issues.append({"source": "link/email", "ref": e["file_name"],
                           "issue": f"refs point to several jobs {sorted(resolved)}"})
    return links, issues


def check_tracker(tracker: list[dict], jobs: list[dict], containers: list[dict]) -> list[dict]:
    """Compare tracker rows with the job system and report conflicts (not fixed)."""
    issues = []
    jobs_by_no = {j["job_no"]: j for j in jobs}
    cntrs = defaultdict(set)
    for c in containers:
        cntrs[c["job_no"]].add(c["container_no"])
    for t in tracker:
        src = f"Ops_Tracker/{t['sheet']}"
        j = jobs_by_no.get(t["job_no"])
        if not j:
            issues.append({"source": src, "ref": t["job_no"], "issue": "job not in job system"})
            t["job_no"] = None
            continue
        if t["bl_no"] and t["bl_no"] != j["bl_no"]:
            issues.append({"source": src, "ref": j["job_no"],
                           "issue": f"B/L {t['bl_no']} differs from job system {j['bl_no']}"})
        extra = set(t["containers"]) - cntrs[j["job_no"]]
        missing = cntrs[j["job_no"]] - set(t["containers"])
        if extra:
            issues.append({"source": src, "ref": j["job_no"],
                           "issue": f"containers not in job system: {sorted(extra)}"})
        if missing and t["containers"]:
            issues.append({"source": src, "ref": j["job_no"],
                           "issue": f"job system containers missing in tracker: {sorted(missing)}"})
        if t["eta_etd"] and j["eta_etd"] and t["eta_etd"] != j["eta_etd"]:
            issues.append({"source": src, "ref": j["job_no"],
                           "issue": f"ETA/ETD {t['eta_etd']} differs from job system {j['eta_etd']}"})
    return issues
