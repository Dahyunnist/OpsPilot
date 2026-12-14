"""Independent in-process domains; only the host chooses dependencies."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from .inquiry import InvestigationReport


@dataclass(frozen=True)
class Handoff:
    task_id: str
    hypothesis: str
    evidence_ids: tuple
    contradictions: tuple
    missing: str
    status: str
    calls: int
    queries: int


def route(session, candidates, conflict=False, experimental=False):
    if session.calls < 2 or session.queries + len(session.cache) < 2:
        return "rules"
    if len(candidates) == 1 and not conflict:
        return "rules"
    if experimental and (conflict or len(candidates) > 1) and session.calls >= 6:
        return "multi"
    return "single"


def supervise(session, experts, *, parallel=False, independent=False, initial=()):
    if len(experts) not in (1,2) or parallel and not independent:
        raise ValueError("require independent bounded tasks")

    def run(item):
        name, (model, domain) = item
        r = session.run(model, domain=domain, initial=initial, turns=4)
        h = r.hypotheses[-1] if r.hypotheses else None
        return Handoff(name, h.cause if h else "", h.support if h else (),
                       h.contradictions if h else (), h.missing if h else r.reason,
                       r.status, r.calls, r.queries), r

    if parallel:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, experts.items()))
    else:
        results = list(map(run, experts.items()))
    merged = InvestigationReport()
    tasks = []
    for task, r in results:
        tasks.append(task)
        merged.calls += r.calls
        merged.queries += r.queries
        merged.observations.extend(r.observations)
        merged.hypotheses.extend(r.hypotheses)
        merged.confirmed.update(r.confirmed)
    conflicts = {h.cause for h in merged.hypotheses if h.contradictions}
    refs = {}
    for cause, ids in merged.confirmed.items():
        for key in ids:
            if key in refs and refs[key] != cause:
                conflicts.update([refs[key], cause])
            refs[key] = cause
    for cause in conflicts:
        merged.confirmed.pop(cause, None)
    merged.status = "supported" if merged.confirmed else "abstain"
    if conflicts:
        merged.reason = "recheck independent support: " + ", ".join(sorted(conflicts))
    if any(t.status == "degraded" for t in tasks):
        merged.status = "degraded"
        merged.reason += " incomplete expert; retain verified evidence only"
    return merged, tasks
