"""Manual live smoke test of the real channels. Never collected by pytest (testpaths = tests).

    uv run python scripts/live_smoke.py P-PM [--dry-run] [--config PATH]

Uses the real ~/.config/keystone/connectors.toml and stored tokens, exactly as the app does.
Sends one synthetic email, one calendar invite and one Slack post to the mapped teammate, looks
each up again, and runs one fetch_new per enabled channel. A fresh random run id keys everything,
so it never collides with a real run. Prints ids, yes/no and counts only: never addresses,
tokens or message bodies. Answers spec 6.3: does Gmail keep our client-set Message-ID?
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from keystone_agent.connectors import auth, build_adapters
from keystone_agent.connectors.base import external_key
from keystone_agent.connectors.config import load_config

failed = False
# addresses (also URL-encoded), Slack bot/app tokens, Google access/client-secret/refresh tokens
_SECRET = re.compile(r"\S+@\S+|\S+%40\S+|xox[a-z]-\S+|xapp-\S+|ya29\.\S+|GOCSPX-\S+|1//\S+")


def redact(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


def step(name: str, fn):
    """Run one step; a failure is printed (type and short text) and the next step still runs."""
    global failed
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - a smoke test reports every failure and carries on
        failed = True
        text = redact(str(e))[:100]
        print(f"  FAIL {name}: {type(e).__name__}: {text}")
        return None


def gmail_steps(ad, email: str, run_id: str) -> None:
    key = external_key(run_id, "smoke-gmail")
    msgid = f"<{key}@keystone.invalid>"
    payload = {"to": email, "subject": f"Keystone smoke test {run_id[:8]}",
               "body": "Synthetic smoke test message. Please ignore."}
    mid = step("gmail deliver", lambda: ad.deliver("email", payload, key))
    if mid is None:
        return
    print(f"  sent, gmail id {mid}")

    def kept() -> bool:
        m = ad._call("GET", f"/messages/{mid}",
                     params={"format": "metadata", "metadataHeaders": "Message-ID"})
        return any(h["name"].lower() == "message-id" and h["value"].strip() == msgid
                   for h in m["payload"]["headers"])

    print(f"  Gmail kept our Message-ID header: {step('gmail header check', kept)}")
    queries = {"rfc822msgid search": f"in:sent rfc822msgid:{msgid}",
               "footer search": f'in:sent "Keystone ref: {key[:20]}"'}
    for attempt in range(3):  # search indexing lags a fresh send
        found = {n: step(n, lambda q=q: bool(ad._list({"q": q}))) for n, q in queries.items()}
        if any(found.values()) or attempt == 2:
            break
        time.sleep(5)
    for name, ok in found.items():
        print(f"  {name}: {'found' if ok else 'NOT found'}")
    print(f"  full lookup (search, footer, SENT label scan): "
          f"{step('gmail lookup', lambda: ad.lookup('email', payload, key))}")
    _fetch("gmail", ad, {"after": int(time.time())})


def calendar_steps(ad, email: str, run_id: str) -> str | None:
    key = external_key(run_id, "smoke-calendar")
    start = (datetime.now(UTC) + timedelta(days=1)).replace(tzinfo=None, microsecond=0)
    payload = {"title": f"Keystone smoke test {run_id[:8]}", "agenda": "Synthetic. Delete me.",
               "start": start.isoformat(), "end": (start + timedelta(minutes=30)).isoformat(),
               "attendees": [{"email": email}]}
    if step("calendar deliver", lambda: ad.deliver("meeting", payload, key)) is None:
        return None
    print(f"  event created, id {key[:12]}... (an invite went out; delete it by hand)")
    print(f"  lookup: {step('calendar lookup', lambda: ad.lookup('meeting', payload, key))}")
    return key


def slack_steps(ad, user: str, run_id: str) -> None:
    key = external_key(run_id, "smoke-slack")
    payload = {"slack_user": user, "text": f"Keystone smoke test {run_id[:8]}. Synthetic."}
    ts = step("slack deliver", lambda: ad.deliver("team", payload, key))
    if ts is None:
        return
    print(f"  posted, ts {ts}")
    print(f"  lookup: {step('slack lookup', lambda: ad.lookup('team', payload, key))}")


def _fetch(channel: str, ad, cursor: dict) -> None:
    out = step(f"{channel} fetch_new", lambda: ad.fetch_new(cursor))
    if out is not None:
        items, new = out
        skipped = {k: v for k, v in new.items() if k.startswith("skipped") and v}
        print(f"  fetch_new: {len(items)} new item(s) {skipped or ''}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("party", help="party id from connectors.toml, e.g. P-PM")
    ap.add_argument("--dry-run", action="store_true", help="check config and credentials only")
    ap.add_argument("--config", type=Path, help="connectors.toml (default: the real one)")
    args = ap.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ValueError as e:
        print(f"bad connectors config: {e}", file=sys.stderr)
        return 2
    if cfg is None or not cfg.enabled:
        print("no connectors config (or no channel enabled): copy connectors.example.toml to "
              "~/.config/keystone/connectors.toml and edit it", file=sys.stderr)
        return 2
    party = cfg.parties.get(args.party)
    if party is None:
        print(f"party {args.party!r} is not in connectors.toml (known: {sorted(cfg.parties)})",
              file=sys.stderr)
        return 2
    needs = {"gmail": party.email, "calendar": party.email, "slack": party.slack_user}
    print(f"channels enabled: {', '.join(sorted(cfg.enabled))}")
    if cfg.enabled & {"gmail", "calendar"}:
        print(f"google credential: {auth.google_status()}")
    if "slack" in cfg.enabled:
        print(f"slack credential: {auth.slack_state()}")
    for ch in sorted(cfg.enabled):
        print(f"{args.party} mapped for {ch}: {'yes' if needs[ch] else 'NO'}")
    if args.dry_run:
        return 0
    if not all(needs[ch] for ch in cfg.enabled):
        print("map the party on every enabled channel first (or disable the channel)",
              file=sys.stderr)
        return 2
    adapters = build_adapters(cfg)
    run_id = uuid.uuid4().hex
    print(f"run id {run_id[:8]}... (fresh, synthetic text only)")
    if "gmail" in adapters:
        print("gmail:")
        gmail_steps(adapters["gmail"], party.email, run_id)
    if "calendar" in adapters:
        print("calendar:")
        event = calendar_steps(adapters["calendar"], party.email, run_id)
        _fetch("calendar", adapters["calendar"], {"meetings": [event] if event else []})
    if "slack" in adapters:
        print("slack:")
        slack_steps(adapters["slack"], party.slack_user, run_id)
        _fetch("slack", adapters["slack"], {})  # first call seeds the cursor, so 0 items
    print("RESULT: " + ("FAILED (see FAIL lines)" if failed else "ok"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
