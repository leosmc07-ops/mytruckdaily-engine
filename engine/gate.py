"""Workflow gate (standard library only: runs before dependencies are installed).

Decides whether the post job should run, and for which slot, then writes run/mode/slot/kind to $GITHUB_OUTPUT.
  test       always runs (nothing is posted)
  scheduled  needs posting_enabled=true in mtd_state; slot = the given one, or the slot due now
  catch-up   same, but takes today's latest started slot however late
A slot that's already in mtd_slots never runs again (the post job also claims it atomically).
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from engine import slots


def _get(path: str) -> list:
    url = f"{os.environ['SUPABASE_URL'].rstrip('/')}/rest/v1/{path}"
    key = os.environ["SUPABASE_SERVICE_KEY"]
    req = urllib.request.Request(url, headers={"apikey": key, "Authorization": f"Bearer {key}",
                                               "User-Agent": "mytruckdaily-gate/1.0"})
    for i in range(4):
        try:
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as e:  # noqa: BLE001
            print(f"Supabase check failed ({type(e).__name__}); retrying")
            time.sleep(5 * (i + 1))
    raise SystemExit("Supabase unreachable")


def decide(mode: str, requested: str, now, enabled: bool, claimed) -> dict:
    """Pure decision (unit-tested). claimed: callable(slot) -> bool."""
    out = {"run": "false", "mode": mode, "slot": "", "kind": ""}
    if mode == "test":
        out.update(run="true")
        return out
    if not enabled:
        print("posting_enabled is OFF: nothing posts until it is switched on")
        return out
    slot = requested
    if slot:
        start, kind = slots.parse_slot(slot)            # raises on a malformed slot
        if start - slots.LEAD[kind] > now:
            print(f"slot {slot} hasn't opened yet")
            return out
    else:
        slot = slots.due_slot(now, catch_up=(mode == "catch-up"))
        if not slot:
            print("no slot due now")
            return out
        _, kind = slots.parse_slot(slot)
    if claimed(slot):
        print(f"slot {slot} already claimed")
        return out
    out.update(run="true", slot=slot, kind=kind)
    return out


def main() -> int:
    mode = os.environ.get("MODE", "scheduled")
    requested = os.environ.get("SLOT", "").strip()
    now = slots.now_ny()
    print(f"trigger: {os.environ.get('SOURCE', '?')}  New York {now:%Y-%m-%d %H:%M %Z}  mode={mode}")
    enabled = claimed = None
    if mode != "test":
        rows = _get("mtd_state?select=value&key=eq.posting_enabled")
        enabled = bool(rows) and str(rows[0]["value"]).lower() == "true"
        claimed = lambda s: bool(_get(f"mtd_slots?select=slot&slot=eq.{urllib.parse.quote(s)}"))  # noqa: E731
    out = decide(mode, requested, now, enabled, claimed)
    print(" ".join(f"{k}={v or '-'}" for k, v in out.items()))
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a", encoding="utf-8") as fh:
            fh.write("".join(f"{k}={v}\n" for k, v in out.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
