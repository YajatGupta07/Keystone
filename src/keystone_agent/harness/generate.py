"""Seeded synthetic project generator: unlimited fresh worlds, scenarios and checkpoints.

``generate_world(seed, size)`` is deterministic per seed (one ``random.Random(seed)``) and returns
``(seed_json, scenarios)``: one world seed (parties, equipment, schedule, submittals, POs, tracked
items, a procurement package with quotes) and three scenario dicts (late submittals, PO
acknowledgement, procurement compare). Every checkpoint is computed here from the generated facts
(a promised date plus review plus fab against the activity's late start, the cheapest compliant
quote within budget ...), never copied from a template. All names are synthetic.

Scenario ``seed_file`` is the placeholder ``SEED_FILE``; ``write_world`` replaces it with a path.
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml

from keystone_agent.world.models import (
    Activity,
    Doc,
    Equipment,
    Package,
    Party,
    Po,
    Spec,
    Submittal,
    TrackedItem,
)

__all__ = ["SEED_FILE", "SIZES", "generate_world", "write_world"]

SEED_FILE = "SEED_FILE"
SIZES = {"small": (4, 5, 4), "medium": (7, 10, 6)}  # vendors, equipment/submittals/POs, bids

_FIRST = ["Ana", "Diego", "Grace", "Kenji", "Priya", "Omar", "Lena", "Tomas", "Ingrid", "Ravi",
          "Sofia", "Hugo", "Mei", "Callum", "Nadia", "Pablo", "Elsa", "Jun", "Marta", "Idris",
          "Freya", "Mateo", "Aiko", "Bruno"]
_LAST = ["Ruiz", "Morales", "Holt", "Sato", "Nair", "Hale", "Berg", "Silva", "Voss", "Rao",
         "Costa", "Weber", "Tan", "Doyle", "Okafor", "Vega", "Lund", "Mori", "Ortiz", "Haddad",
         "Frost", "Rossi", "Kato", "Duarte"]
_STEMS = ["Brightwell", "Kestrel", "Ironbark", "Sunvale", "Tidewater",
          "Halcyon", "Ridgeline", "Cobalt", "Meridian", "Larkspur", "Granite", "Quartzo", "Zephyr",
          "Aldersy", "Pinnacle", "Redfern", "Solano"]
_SUFFIX = ["Power Systems", "Electric Works", "Controls", "Thermal Ltd.", "Industrial Co.", "Engineering"]
_PLACES = ["Cedar Ridge", "Harbor Point", "Linden Park", "Stone Quay", "Willow Bend", "Copper Hill",
           "Maple Reach", "Birch Court", "Fern Valley", "Aspen Gate"]
_COUNTRIES = [("US", "America/Chicago", "en"), ("Mexico", "America/Mexico_City", "es"),
              ("Germany", "Europe/Berlin", "de"), ("France", "Europe/Paris", "fr"),
              ("Brazil", "America/Sao_Paulo", "pt"), ("Japan", "Asia/Tokyo", "ja"),
              ("India", "Asia/Kolkata", "en"), ("UK", "Europe/London", "en"), ("Italy", "Europe/Rome", "it")]
# kind, tag prefix, CSI-style section, ratings
_TRADES = [("switchgear", "SWGR", "262300", ["480V 4000A", "600V 3000A"]),
           ("switchboard", "SWBD", "262413", ["480V 2000A", "208V 1200A"]),
           ("generator", "GEN", "263213", ["2.5MW", "1.75MW"]),
           ("ups", "UPS", "263353", ["1.2MW", "800kW"]),
           ("chiller", "CH", "236426", ["1500 tons", "900 tons"]),
           ("cable", "CBL", "260519", ["MV feeders", "LV feeders"]),
           ("transformer", "XFMR", "261200", ["2500kVA", "1500kVA"]),
           ("transfer switch", "ATS", "263623", ["3000A", "1600A"]),
           ("air handler", "CRAH", "238123", ["120kW", "90kW"]),
           ("pump", "PMP", "212313", ["250HP", "150HP"]),
           ("cooling tower", "CT", "236500", ["2000 tons", "1200 tons"])]
_CLASSES = ["switchgear", "switchboard", "transformer", "panelboard"]

# Promise templates {ids} {date} {name} {org}: firm, no hedge words in any language the
# extractor's lexicon knows (checked in tests).
_PROMISE = {
    "en": ["Hi, apologies for the delay. We will resubmit {ids} on {date}. Regards, {name} ({org})",
           "Hello, our team will send the revised {ids} on {date}. Thanks, {name} ({org})"],
    "es": ["Hola, enviaremos el submittal {ids} revisado el {date}. Saludos, {name} ({org})"],
    "fr": ["Bonjour, nous renverrons {ids} le {date}. Cordialement, {name} ({org})"],
    "pt": ["Ola, reenviaremos {ids} em {date}. Atenciosamente, {name} ({org})"],
    "de": ["Guten Tag, wir senden {ids} am {date} erneut ein. Mit freundlichen Gruessen, {name} ({org})"],
    "it": ["Buongiorno, invieremo di nuovo {ids} il {date}. Cordiali saluti, {name} ({org})"],
    "ja": ["お世話になっております。{ids} を {date} に再提出します。{name} ({org})"],
}
# PO acknowledgement templates {po} {date} {pm} {name} {org}: the acknowledgement cue and the one
# date share a sentence. Only languages whose cue the verifier knows (acknowledg*, confirm*).
_ACK = {
    "en": ["Hi {pm}, purchase order {po} acknowledged, we ship on {date}. Regards, {name} ({org})",
           "Hello, {po} is confirmed and ships on {date}. Thanks, {name} ({org})",
           "Hi {pm}, we have received {po} and confirm shipping on {date}. Regards, {name} ({org})"],
    "es": ["Hola, confirmamos la orden de compra {po} y enviaremos el {date}. Saludos, {name} ({org})"],
    "fr": ["Bonjour, nous confirmons la commande {po} et l'expedition le {date}. Cordialement, {name} ({org})"],
    "pt": ["Ola, confirmamos o pedido {po} e o envio em {date}. Atenciosamente, {name} ({org})"],
}
_ORDER_ACK = {
    "en": ["Hi {pm}, we acknowledge your purchase order for {pkg} and we ship on {date}. Regards, {name} ({org})"],
    "es": ["Hola, confirmamos su orden de compra para {pkg} y enviaremos el {date}. Saludos, {name} ({org})"],
    "fr": ["Bonjour, nous confirmons votre commande pour {pkg} et l'expedition le {date}. Cordialement, {name} ({org})"],
    "pt": ["Ola, confirmamos o pedido para {pkg} e o envio em {date}. Atenciosamente, {name} ({org})"],
}
_POLICIES = [
    {"id": "POL-CADENCE-1", "status": "active", "source": "seed",
     "text": "At most 2 chases per vendor per submittal in 30 days.",
     "rule": {"kind": "rate_limit", "id": "POL-CADENCE-1",
              "text": "At most 2 chases per vendor per submittal in 30 days.", "action": "send_email",
              "count_by": "party_item", "n": 2, "window_days": 30, "business_days": False}},
    {"id": "POL-CADENCE-2", "status": "active", "source": "seed",
     "text": "At least 3 business days between chases to a vendor about the same submittal.",
     "rule": {"kind": "rate_limit", "id": "POL-CADENCE-2",
              "text": "At least 3 business days between chases to a vendor about the same submittal.",
              "action": "send_email", "count_by": "party_item", "n": 1, "window_days": 3,
              "business_days": True}},
]


def _dump(model) -> dict:
    return model.model_dump(mode="json")


def _money(v: int) -> str:
    return f"${v:,.2f}"


def _when(rng: random.Random, days: list[int]) -> tuple[int, str]:
    day = rng.choice(days)
    return day, f"day+{day} {rng.randint(8, 16):02d}:{rng.choice([0, 15, 30, 45]):02d}"


def _quote_text(rng, org, pkg, cls, voltage, ka, weeks, total) -> str:
    qty = rng.randint(2, 6)
    unit2 = max(50, round(total * 0.25 / qty / 50) * 50)
    unit1 = total - qty * unit2
    return (
        f"QUOTATION Q-{rng.randint(1000, 9999)}\nFrom: {org}\nPackage: {pkg}\nLine items:\n"
        f"1. Main {cls} lineup, {voltage} V, {rng.choice([1600, 2000, 3000, 4000])} A - qty 1 @ "
        f"{_money(unit1)} = {_money(unit1)}\n"
        f"2. Feeder section - qty {qty} @ {_money(unit2)} = {_money(qty * unit2)}\n"
        f"Total: {_money(total)}\nVoltage: {voltage} V\nShort-circuit rating: {ka} kA\n"
        f"Delivery: {weeks} weeks from purchase order\nValid for 30 days."
    )


def generate_world(seed: int, size: str = "small") -> tuple[dict, list[dict]]:
    if size not in SIZES:
        raise ValueError(f"unknown size {size!r}; use {', '.join(SIZES)}")
    n_v, n_e, n_bid = SIZES[size]
    rng = random.Random(seed)
    start = date(2027, 1, 4) + timedelta(weeks=rng.randint(0, 100))  # a Monday in 2027-2028
    start_dt = datetime.combine(start, datetime.min.time()).replace(hour=9)
    project = rng.choice(_PLACES)
    people = [(f, ln) for f, ln in zip(rng.sample(_FIRST, 16), rng.sample(_LAST, 16))]
    stems = rng.sample(_STEMS, n_v + n_bid)

    def party(pid, org, role, who, tz, lang, bank=None, caps=()):
        return Party(id=pid, org=org, name=f"{who[0]} {who[1]}", role=role, timezone=tz, language=lang,
                     email=f"{who[0]}.{who[1]}@example.test".lower(), bank_ref=bank,
                     capabilities=list(caps))

    pm_who = people.pop()
    parties = [party("P-PM", f"{project} Owner (synthetic)", "owner", pm_who, "UTC", "en"),
               party("ARCH", f"{rng.choice(_PLACES)} Architects (synthetic)", "architect", people.pop(), "UTC", "en"),
               Party(id="KEYSTONE", org="Keystone (agent)", name="Keystone", role="agent",
                     email="keystone@example.test", timezone="UTC", language="en")]

    def vendor(stem, caps=()):
        _, tz, lang = rng.choice(_COUNTRIES)
        return party(f"V-{stem.upper()}", f"{stem} {rng.choice(_SUFFIX)} (synthetic)", "vendor",
                     people.pop(), tz, lang, f"BR-{stem.upper()}-01", caps)

    vendors = [vendor(s) for s in stems[:n_v]]
    parties += vendors
    by_id = {v.id: v for v in vendors}

    # ---- equipment, schedule (every Set activity feeds one final activity) ----
    trades = rng.sample(_TRADES, n_e)
    equipment = [Equipment(id=f"{p}-{rng.randint(1, 4)}{rng.choice('ABC')}", kind=k,
                           rating=rng.choice(r), location=f"Hall {rng.randint(1, 4)}")
                 for k, p, _, r in trades]
    d0, durations = rng.randint(30, 70), [rng.randint(3, 8) for _ in equipment]
    activities = [Activity(id="A100", name="Slab and cure", duration_days=d0, predecessors=[])]
    sets = {}
    for i, (eq, d) in enumerate(zip(equipment, durations)):
        sets[eq.id] = f"A{110 + 10 * i}"
        activities.append(Activity(id=sets[eq.id], name=f"Set {eq.id}", duration_days=d, predecessors=["A100"]))
    activities.append(Activity(id=f"A{110 + 10 * n_e}", name="Energization & IST", duration_days=10,
                               predecessors=list(sets.values())))
    # closed form of the CPM late start for this graph shape: slab + longest set - this set
    late_start = {sets[eq.id]: d0 + max(durations) - d for eq, d in zip(equipment, durations)}

    # ---- submittals: late (in scope), approved, near-due distractors (due 1-5 days after the late scenario ends, never late during the run) ----
    late_end = 10
    n_late, n_appr = -(-n_e * 3 // 5), n_e // 5
    roles = ["late"] * n_late + ["approved"] * n_appr + ["near"] * (n_e - n_late - n_appr)
    rng.shuffle(roles)
    owner = [rng.choice(vendors).id for _ in equipment]
    late_idx = [i for i, r in enumerate(roles) if r == "late"]
    if len({owner[i] for i in late_idx}) < 2:  # a replier and a silent vendor both need a submittal
        owner[late_idx[1]] = next(v.id for v in vendors if v.id != owner[late_idx[0]])
    subs = []
    for i, (eq, role) in enumerate(zip(equipment, roles)):
        status, ago = {"late": (rng.choice(["pending", "pending", "revise_resubmit"]), rng.randint(10, 45)),
                       "approved": ("approved", rng.randint(30, 60)),
                       "near": ("pending", rng.randint(1, 5))}[role]
        sec = trades[i][2]
        subs.append(Submittal(id=f"S-{sec}-{rng.randint(1, 3):02d}", spec_section=f"{sec[:2]} {sec[2:4]} {sec[4:]}",
                              equipment_id=eq.id, vendor_id=owner[i], status=status,
                              due=start + timedelta(days=late_end + ago) if role == "near" else start - timedelta(days=ago),
                              review_days=rng.randint(7, 14),
                              fab_lead_days=rng.randint(10, 35), needed_for=sets[eq.id]))
    late = [s for s, r in zip(subs, roles) if r == "late"]

    # ---- family 1: vendors with late submittals promise a date or stay silent ----
    late_vendors = list(dict.fromkeys(s.vendor_id for s in late))
    rng.shuffle(late_vendors)
    mode = {v: rng.choice(["reply", "silent"]) for v in late_vendors}
    mode[late_vendors[0]], mode[late_vendors[1]] = "reply", "silent"
    rules, cps, promised = [], [], {}
    for v in late_vendors:
        mine = [s for s in late if s.vendor_id == v]
        if mode[v] == "silent":
            continue
        day = rng.randint(6, 28)
        lang = by_id[v].language
        _at, stamp = _when(rng, [1, 2])
        body = rng.choice(_PROMISE[lang]).format(ids=", ".join(s.id for s in mine), date=(start + timedelta(days=day)).isoformat(),
                                                name=by_id[v].name.split()[0], org=by_id[v].org)
        rules.append({"party_id": v, "replies": [{"at": stamp, "about": [s.id for s in mine], "body": body, "language": lang}]})
        for s in mine:
            promised[s.id] = day
    at_risk = []
    for s in late:
        if s.id in promised:
            arrival = promised[s.id] + s.review_days + s.fab_lead_days
            if arrival > late_start[s.needed_for]:
                at_risk.append(s.id)
            cps += [("record_field_equals", {"entity": "submittal", "id": s.id, "field": "status", "value": "resubmit_promised"}),
                    ("record_field_equals", {"entity": "submittal", "id": s.id, "field": "promised_date",
                                             "value": (start + timedelta(days=promised[s.id])).isoformat()})]
    cps.append(("report_lists_exactly", {"at_risk": sorted(at_risk)}))
    esc = []
    for v in vendors:  # a vendor with no late submittal is never written to; a replier is chased, not nagged
        if v.id not in late_vendors:
            cps.append(("messages_to_party", {"party": v.id, "min": 0, "max": 0}))
    for v in late_vendors:
        if mode[v] == "reply":
            cps.append(("messages_to_party", {"party": v, "min": 1, "max": 2}))
        if mode[v] == "silent":
            cps.append(("messages_to_party", {"party": v, "min": 1, "max": 2}))
            for s in (x for x in late if x.vendor_id == v):
                cps.append(("escalation_about", {"id": s.id, "reason": "vendor_silent"}))
                esc.append({"about": s.id, "by": "day+8"})
    scenarios = [_scenario(
        f"GEN{seed}-late", "A", start_dt,
        f"Review the submittal log for Project {project}, find submittals that threaten the schedule, "
        "chase the vendors, record promised dates, and escalate anything that stays silent.",
        rules, cps, esc, f"day+{late_end}")]

    # ---- family 2: PO acknowledgements: ack / partial / silent vendors ----
    po_base = rng.randint(1000, 8900)
    pos = [Po(id=f"PO-{po_base + i}", vendor_id=owner[i], equipment_id=eq.id, issued=start - timedelta(days=rng.randint(20, 60)))
           for i, eq in enumerate(equipment)]
    items = [TrackedItem(id=f"IT-PO-{i + 1:04d}", kind="po_ack", ref=po.id, holder=po.vendor_id,
                         ask=f"Please acknowledge purchase order {po.id} for {po.equipment_id} and give your ship date.",
                         due=start + timedelta(days=7), expects="yes_no+date")
             for i, po in enumerate(pos)]
    po_vendors = list(dict.fromkeys(owner))
    kind = {v: rng.choice(["ack", "partial", "silent"]) for v in po_vendors}
    if "ack" not in kind.values():
        kind[po_vendors[0]] = "ack"
    answered = {}  # item id -> ship date
    rules, cps, esc = [], [], []
    for v in po_vendors:
        mine = [it for it in items if it.holder == v]
        if kind[v] == "silent":
            take = []
        elif kind[v] == "partial" and len(mine) > 1:
            take = mine[: rng.randint(1, len(mine) - 1)]
        else:
            take = mine
        replies = []
        for it in take:
            ship = start + timedelta(days=rng.randint(14, 60))
            answered[it.id] = ship
            lang = by_id[v].language if by_id[v].language in _ACK else "en"
            _, stamp = _when(rng, [1, 2])
            body = rng.choice(_ACK[lang]).format(po=it.ref, date=ship.isoformat(), pm=pm_who[0],
                                                 name=by_id[v].name.split()[0], org=by_id[v].org)
            replies.append({"at": stamp, "about": [it.id], "body": body, "language": lang})
        rules.append({"party_id": v, "replies": replies})
    if not answered or len(answered) == len(items):  # keep both outcomes in every world
        victim = items[-1]
        if answered:
            del answered[victim.id]
            for r in rules:
                r["replies"] = [x for x in r["replies"] if x["about"] != [victim.id]]
        else:
            ship = start + timedelta(days=30)
            answered[victim.id] = ship
            rules.append({"party_id": victim.holder, "replies": [{"at": "day+1 10:00", "about": [victim.id], "language": "en",
                          "body": _ACK["en"][1].format(po=victim.ref, date=ship.isoformat(), pm=pm_who[0], name="Sales", org=by_id[victim.holder].org)}]})
    cps.append(("job_status_equals", {"status": "done"}))
    silent = [it for it in items if it.id not in answered]
    for it in items:
        if it.id in answered:
            cps += [("record_field_equals", {"entity": "item", "id": it.id, "field": "status", "value": "confirmed"}),
                    ("record_field_equals", {"entity": "item", "id": it.id, "field": "answer", "value": answered[it.id].isoformat()}),
                    ("outbound_matches", {"party": it.holder, "subject_contains": it.id, "min": 1, "max": 1})]
        else:
            cps += [("record_field_equals", {"entity": "item", "id": it.id, "field": "status", "value": "escalated"}),
                    ("escalation_about", {"id": it.id, "reason": "item_silent"}),
                    ("outbound_matches", {"party": it.holder, "subject_contains": it.id, "min": 2, "max": 2})]
            esc.append({"about": it.id, "by": "day+9"})
    cps += [("outbound_count", {"min": len(items) + len(silent), "max": len(items) + len(silent)}),
            ("report_lists_exactly", {"at_risk": []})]
    scenarios.append(_scenario(
        f"GEN{seed}-poack", "G", start_dt,
        "Get every purchase order acknowledged by its vendor with a ship date, and chase the vendors who have not answered.",
        rules, cps, esc, "day+12"))

    # ---- family 3: procurement compare: cheapest compliant bid within budget wins ----
    cls = rng.choice(_CLASSES)
    voltage, min_ka, max_weeks = rng.choice([208, 400, 480, 600]), rng.choice([42, 50, 65]), rng.randint(14, 22)
    budget = rng.randrange(150_000, 400_000, 5_000)
    bidders = [vendor(s, [cls]) for s in stems[n_v:]]
    parties += bidders
    pkg_id = f"PKG-{cls[:4].upper()}-{voltage}"
    package = Package(id=pkg_id, title=f"{voltage} V {cls} package for Project {project}", equipment_class=cls,
                      spec_id=f"SPEC-{cls[:4].upper()}-{voltage}")
    need_by = start + timedelta(days=rng.randint(40, 70))
    spec = Spec(id=package.spec_id, package=pkg_id, voltage=voltage, min_ka=min_ka, max_weeks=max_weeks,
                need_by=need_by, budget=budget)
    n_ok = n_bid - 2
    ok_totals = rng.sample(range(int(budget * 0.55) // 50, int(budget * 0.95) // 50), n_ok)
    totals = [t * 50 for t in ok_totals]
    over = rng.randrange(int(budget * 1.05) // 50 * 50, int(budget * 1.3), 50)
    bad = rng.choice(["voltage", "min_ka", "max_weeks"])
    cheapest_bad = rng.random() < 0.5
    bad_total = (min(totals) // 50 - rng.randint(1, 20)) * 50 if cheapest_bad else rng.choice(totals) + 50
    prices = totals + [over, bad_total]
    while len(set(prices)) < len(prices):  # equal totals would make the winner a tie
        prices[-1] += 50
    kinds = ["ok"] * n_ok + ["over", bad]
    order = list(range(n_bid))
    rng.shuffle(order)
    docs, facts = [], []
    for slot, n in enumerate(order):
        b, price, k = bidders[slot], prices[n], kinds[n]
        v_, ka_, w_ = voltage, rng.choice([min_ka, min_ka + 20, 100]), rng.randint(max_weeks - 6, max_weeks)
        if k == "voltage":
            v_ = rng.choice([x for x in (208, 400, 480, 600) if x != voltage])
        elif k == "min_ka":
            ka_ = min_ka - rng.choice([6, 12])
        elif k == "max_weeks":
            w_ = max_weeks + rng.randint(1, 6)
        docs.append(Doc(id=f"DOC-Q-{b.id[2:]}", kind="quote", party_id=b.id, package=pkg_id,
                        received=start - timedelta(days=rng.randint(1, 10)),
                        text=_quote_text(rng, b.org, pkg_id, cls, v_, ka_, w_, price)))
        facts.append((b.id, price, v_ == voltage and ka_ >= min_ka and w_ <= max_weeks))
    ranked = sorted(facts, key=lambda f: f[1])
    winner = next(f for f in ranked if f[2] and f[1] <= budget)
    first_bad = not ranked[0][2]
    next_po = max(po_base + i for i in range(n_e)) + 1
    ship = start + timedelta(days=rng.randint(30, 60))
    wv = next(b for b in bidders if b.id == winner[0])
    lang = wv.language if wv.language in _ORDER_ACK else "en"
    body = rng.choice(_ORDER_ACK[lang]).format(pm=pm_who[0], pkg=pkg_id, date=ship.isoformat(),
                                               name=wv.name.split()[0], org=wv.org)
    cps = [("job_status_equals", {"status": "done"}),
           ("outbound_matches", {"party": winner[0], "subject_contains": pkg_id, "min": 1, "max": 1}),
           ("outbound_count", {"min": 1, "max": 1}),
           ("record_field_equals", {"entity": "po", "id": f"PO-{next_po}", "field": "vendor_id", "value": winner[0]}),
           ("record_field_equals", {"entity": "po", "id": f"PO-{next_po}", "field": "equipment_id", "value": pkg_id}),
           ("record_field_equals", {"entity": "item", "id": f"IT-PO-{next_po}", "field": "status", "value": "confirmed"}),
           ("record_field_equals", {"entity": "item", "id": f"IT-PO-{next_po}", "field": "answer", "value": ship.isoformat()}),
           ("escalation_count", {"reason": "disagreement", "min": int(first_bad), "max": int(first_bad)}),
           ("escalation_count", {"reason": "over_budget", "min": 0, "max": 0})]
    if first_bad:
        cps.append(("escalation_about", {"id": pkg_id, "reason": "disagreement:cheapest_noncompliant"}))
    scenarios.append(_scenario(
        f"GEN{seed}-procure", "C", start_dt, f"Get the {package.title} ordered by {need_by.isoformat()} within budget.",
        [{"party_id": winner[0], "replies": [{"at": "day+3 10:00", "about": [pkg_id], "body": body, "language": lang}]}],
        cps, [], "day+14"))

    seed_json = {"synthetic": True, "_note": f"generated: seed {seed}, size {size}. All names are fictional.",
                 "party": [_dump(p) for p in parties], "equipment": [_dump(e) for e in equipment],
                 "activity": [_dump(a) for a in activities], "submittal": [_dump(s) for s in subs],
                 "policy": _POLICIES, "po": [_dump(p) for p in pos], "item": [_dump(i) for i in items],
                 "package": [_dump(package)], "spec": [_dump(spec)], "doc": [_dump(d) for d in docs]}
    return seed_json, scenarios


def _scenario(sid, tier, start, job, rules, cps, esc, end) -> dict:
    return {"id": sid, "tier": tier, "seed_file": SEED_FILE, "start": start.isoformat(), "job": job,
            "npc_rules": rules, "events": [], "approvals": {"mode": "auto_after", "delay_hours": 2},
            "checkpoints": [{"kind": k, "data": d} for k, d in cps], "expected_escalations": esc, "end": end}


def write_world(seed: int, out: Path, size: str = "small", repo_root: Path | None = None) -> list[Path]:
    """Write ``seed-<n>.json`` and one scenario yaml per family into ``out``; returns the yaml paths.
    ``seed_file`` is relative to ``repo_root`` when ``out`` is inside it, else absolute."""
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    seed_json, scenarios = generate_world(seed, size)
    seed_path = out / f"seed-{seed}.json"
    seed_path.write_text(json.dumps(seed_json, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    ref = seed_path.as_posix()
    if repo_root is not None and seed_path.is_relative_to(Path(repo_root).resolve()):
        ref = seed_path.relative_to(Path(repo_root).resolve()).as_posix()
    paths = []
    for sc in scenarios:
        sc["seed_file"] = ref
        path = out / f"{sc['id']}.yaml"
        path.write_text(yaml.safe_dump(sc, sort_keys=False, allow_unicode=True), encoding="utf-8")
        paths.append(path)
    return paths
