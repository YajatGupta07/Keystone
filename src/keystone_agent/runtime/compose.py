"""Composed plans for unseen jobs (R72d P3): the pure parts, over records only.

The model only picks whitelisted steps and slots (``jobspec.validate_composition``); everything
here is deterministic code over the world: the human-readable plan a PM approves, the read-only
steps (they reuse ``specialists/procure.py``), and the claim-checkable report lines.
"""

from __future__ import annotations

from keystone_agent.runtime.jobspec import COMPOSE_STEPS, JobSpec, step_item_ids, step_tier
from keystone_agent.runtime.procure import checked_bids, parse_quote
from keystone_agent.specialists.procure import (
    BidRow,
    Check,
    compare_bids,
    find_vendors,
    spec_currency,
)
from keystone_agent.world.store import WorldStore

__all__ = ["item_lines", "package_lines", "plan_records", "plan_text", "read_step", "report_lines"]

_TIER_NAME = {0: "read-only", 2: "sends email, needs approval"}


def _package_records(store: WorldStore, pkg_id: str) -> list[str]:
    docs = sorted(d["id"] for d in store.query("doc", package=pkg_id, kind="quote"))
    return [pkg_id, *docs]


def _step_records(step, store: WorldStore) -> list[str]:
    if COMPOSE_STEPS[step.specialist][1] == "package":
        return _package_records(store, step.slots["package"])
    return step_item_ids(step, store) if step.slots or step.specialist != "report" else []


def plan_records(spec: JobSpec, store: WorldStore) -> list[str]:
    """Every record id the plan reads or acts on (the approval's evidence), in step order."""
    out: list[str] = []
    for step in spec.steps or []:
        out += [r for r in _step_records(step, store) if r not in out]
    return out


def plan_text(job_id: str, spec: JobSpec, store: WorldStore, how: str) -> tuple[str, list[dict]]:
    """``(text, steps)``: a numbered, human-readable plan with each step's tier and the records
    it matched. Tiers come from the code table, never from the model's output."""
    steps, lines = [], [f"Plan for {job_id}, {how}. Nothing runs until you approve it:"]
    for n, step in enumerate(spec.steps or [], 1):
        tier, records = step_tier(step.specialist), _step_records(step, store)
        slots = ", ".join(f"{k}={v}" for k, v in sorted(step.slots.items())) or "no slots"
        lines.append(
            f"{n}. {step.specialist} ({slots}) - tier {tier}, {_TIER_NAME.get(tier, 'external')}; "
            f"records: {', '.join(records) or 'none'}"
        )
        steps.append({"n": n, "specialist": step.specialist, "slots": dict(step.slots),
                      "tier": tier, "records": records})
    return "\n".join(lines), steps


def read_step(name: str, slots: dict[str, str], store: WorldStore) -> tuple[str, dict]:
    """``(rule, output)`` of one read-only step, from code over the package's records."""
    pkg_id = slots["package"]
    pkg = store.get("package", pkg_id)
    if name == "find_vendors":
        vendors = [v.vendor_id for v in find_vendors(store, pkg["equipment_class"])]
        return "vendors whose capabilities list the equipment class", {"package": pkg_id, "vendors": vendors}
    rows = compare_bids(store, pkg_id, spec_currency(store.get("spec", pkg["spec_id"]), pkg))
    if name == "compare_bids":
        return "quotes parsed and verified, ranked by computed total", {
            "package": pkg_id, "bids": [r.model_dump(exclude={"citations"}) for r in rows]}
    _, checks = checked_bids(store, rows, store.get("spec", pkg["spec_id"]))
    return "pass/fail/unknown per requirement; unknown is no pass", {
        "package": pkg_id, "checks": {d: [c.model_dump() for c in cs] for d, cs in checks.items()}}


def _rec(id_: str, quote: str | None = None) -> dict:
    return {"kind": "record", "id": id_, "quote": quote}


def package_lines(store: WorldStore, pkg_id: str, names: set[str], outs: dict[str, dict] | None = None) -> list[dict]:
    """Report lines for the package steps that ran (``names``), each citing its records.

    ``outs`` maps a step name to its output as the engine read it through the specialists
    interface; without it (tests, pure code) each is computed in process by ``read_step``."""
    pkg = store.get("package", pkg_id)
    if outs is None:
        outs = {n: read_step(n, {"package": pkg_id}, store)[1] for n in names}
    lines: list[dict] = []
    if "find_vendors" in names:
        vendors = outs["find_vendors"]["vendors"]
        lines.append({
            "text": f"Vendors on file for {pkg_id}: {', '.join(vendors) or 'none'}",
            "evidence": [_rec(pkg_id), *(_rec(v) for v in vendors)], "confidence": 1.0,
        })
    if names & {"compare_bids", "spec_check"}:
        spec = store.get("spec", pkg["spec_id"])
        bids = outs["compare_bids"]["bids"] if "compare_bids" in names else []
        rows = [BidRow.model_validate({**b, "citations": []}) for b in bids]
        raw = outs["spec_check"]["checks"] if "spec_check" in names else {}
        # the ledger sorts keys: bid rank order when compare_bids ran, else doc id order
        order = [r.doc_id for r in rows if r.doc_id in raw] if rows else sorted(raw)
        checks = {d: [Check.model_validate(c) for c in raw[d]] for d in order}
        # quote text for evidence only; the verdicts, totals and lead times are the interface's
        parses = {r.doc_id: parse_quote(store.get("doc", r.doc_id)) for r in rows if "unverified" not in r.flags}
        by_doc = {r.doc_id: r for r in rows}
        for doc_id in by_doc or checks:
            r, q = by_doc.get(doc_id), parses.get(doc_id)
            if r is not None and "compare_bids" in names:
                lead = (f"lead time {r.lead_weeks:g} weeks" if r.lead_weeks is not None
                        else f"lead time {r.lead_days:g} days" if r.lead_days is not None
                        else "lead time not stated")
                cur = "" if r.currency in (None, "USD") else f" {r.currency}"
                lines.append({
                    "text": f"Bid {r.doc_id} from {r.party_id} for {pkg_id}: rank {r.rank} by total price, total "
                    f"{r.computed_total:,.2f}{cur}, {lead}" if r.computed_total is not None
                    else f"Bid {r.doc_id} from {r.party_id} for {pkg_id} could not be verified",
                    "evidence": [_rec(r.doc_id, q.stated_total.quote if q and q.stated_total else None),
                                 *([_rec(r.doc_id, r.lead_quote)] if r.lead_quote else [])],
                    "confidence": 1.0,
                })
            if "spec_check" in names and doc_id in checks:
                lines.append({
                    "text": f"Spec checks of {doc_id} against {spec['id']}: "
                    + ", ".join(f"{c.requirement} {c.verdict}" for c in checks[doc_id]),
                    "evidence": [_rec(spec["id"]), *(_rec(doc_id, c.quote) for c in checks[doc_id] if c.quote)],
                    "confidence": 1.0,
                })
        if "compare_bids" in names:
            def weeks(r):
                return r.lead_weeks if r.lead_weeks is not None else r.lead_days / 7

            timed = [r for r in rows if r.computed_total is not None
                     and (r.lead_weeks is not None or r.lead_days is not None)]
            if timed:
                best = min(weeks(r) for r in timed)
                fast = [r for r in timed if weeks(r) == best]
                own = ", ".join(
                    f"{r.doc_id} ({r.lead_weeks:g} weeks)" if r.lead_weeks is not None
                    else f"{r.doc_id} ({r.lead_days:g} days)" for r in fast)
                lines.append({
                    "text": f"Shortest lead time for {pkg_id}: {own}",
                    "evidence": [_rec(r.doc_id, r.lead_quote) for r in fast], "confidence": 1.0,
                })
        if "spec_check" in names:
            ok = [d for d, cs in checks.items() if all(c.verdict == "pass" for c in cs)]
            lines.append({
                "text": f"Bids that comply with {spec['id']}: {', '.join(ok)}" if ok
                else f"No bid complies with {spec['id']}",
                "evidence": [_rec(spec["id"]), *(_rec(d, c.quote) for d in ok for c in checks[d] if c.quote)],
                "confidence": 1.0,
            })
    return lines


def item_lines(items: list[dict]) -> list[dict]:
    lines = []
    for i in items:
        text = f"{i['id']} ({i['kind']} {i['ref']}, holder {i['holder']}): {i['status']}"
        if i.get("answer"):
            text += f", answer {i['answer']}"
        lines.append({"text": text, "evidence": [_rec(i["id"])], "confidence": 1.0})
    return lines


def report_lines(spec: JobSpec, store: WorldStore, outs: dict[str, dict[str, dict]] | None = None) -> list[dict]:
    """The report of what the earlier steps produced and the items the plan touched."""
    names: dict[str, set[str]] = {}
    ids: list[str] = []
    for step in spec.steps or []:
        if COMPOSE_STEPS[step.specialist][1] == "package":
            names.setdefault(step.slots["package"], set()).add(step.specialist)
        else:
            ids += [i for i in step_item_ids(step, store) if i not in ids]
    lines = [ln for pkg, ns in names.items() for ln in package_lines(store, pkg, ns, outs and outs[pkg])]
    wanted = set(ids)
    return lines + item_lines([i for i in store.query("item") if i["id"] in wanted])
