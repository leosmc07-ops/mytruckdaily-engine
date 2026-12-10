"""Weekly Instagram token check (token-check.yml), independent of posting so the token never lapses.

Read-only check that the token works and belongs to IG_USER_ID, refresh when 30 days or fewer remain, and email an
alert if the token is invalid, the account doesn't match, or it's close to expiring and couldn't be refreshed.
Token values are never printed.
"""
import sys
from datetime import datetime, timezone

from engine import alerts
from engine.config import env, log, redact
from engine.ig_token import InstagramToken, TokenError
from engine.instagram import InstagramError, InstagramPublisher
from engine.store import store

WARN_DAYS = 10


def main() -> int:
    st = store()
    week = datetime.now(timezone.utc).strftime("token-%G-W%V")
    problems = []
    try:
        tok = InstagramToken()
        info = tok.ensure()
        ig = InstagramPublisher(tok.token, env("IG_USER_ID"))
        me = ig.me()
        if str(me.get("user_id")) != env("IG_USER_ID"):
            problems.append(f"the token belongs to @{me.get('username')} (user id {me.get('user_id')}), "
                            "not the IG_USER_ID account")
        status = tok.status()
        log(f"token OK for @{me.get('username')}; refreshed now: {info['refreshed']}; "
            f"days left: {status['days_left']}; last refresh: {status['last_refresh_days_ago']} days ago")
        if info["error"]:
            log(f"refresh note: {info['error']}")
        if status["days_left"] is not None and status["days_left"] < WARN_DAYS:
            problems.append(f"only {status['days_left']} days left and the refresh failed: {info['error'] or '?'}")
    except InstagramError as e:
        problems.append(e.report())
    except TokenError as e:
        problems.append(str(e))
    except Exception as e:  # noqa: BLE001
        problems.append(f"{type(e).__name__}: {redact(e)}")
    if problems:
        detail = "\n".join(redact(p) for p in problems)
        log(f"TOKEN PROBLEM: {detail}")
        alerts.slot_alert(st, week, "instagram token problem",
                          f"The weekly Instagram token check found a problem:\n{detail}\n\n"
                          "Fix: generate a new long-lived token for @mytruckdaily (Meta App Dashboard > Instagram > "
                          "API setup with Instagram login) and run: gh secret set IG_ACCESS_TOKEN")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
