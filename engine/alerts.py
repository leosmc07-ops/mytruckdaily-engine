"""Email alerts through Resend. Resend's edge blocks default library user agents (403 / error 1010), so every request
sends an explicit User-Agent. Alerts never contain secrets (everything passes through redact()).
"""
import requests

from engine.config import UA, env, log, redact, run_url

RESEND = "https://api.resend.com/emails"
SENDER = "My Truck Daily <onboarding@resend.dev>"


def send(subject: str, text: str, session=None) -> bool:
    key, to = env("RESEND_API_KEY"), env("ALERT_EMAIL")
    subject, text = redact(subject)[:180], redact(text)[:9000]
    if not key or not to:
        log(f"   alert not emailed (RESEND_API_KEY / ALERT_EMAIL not set): {subject}")
        return False
    s = session or requests
    try:
        r = s.post(RESEND, json={"from": SENDER, "to": [to], "subject": subject, "text": text}, timeout=30,
                   headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": UA})
    except requests.RequestException as e:
        log(f"   alert email failed ({type(e).__name__}): {subject}")
        return False
    if r.status_code >= 300:
        log(f"   alert email failed: Resend HTTP {r.status_code} {redact(r.text[:300])}")
        return False
    log(f"   alert emailed: {subject}")
    return True


def slot_alert(store, slot: str, reason: str, detail: str) -> None:
    """Email once per (slot, reason). The Supabase watchdog uses the same mtd_alerts table, so it won't repeat it."""
    try:
        first = store.first_alert(slot, reason)
    except Exception as e:  # noqa: BLE001
        log(f"   could not record alert ({str(e)[:120]}); emailing anyway")
        first = True
    if first:
        send(f"My Truck Daily: slot {slot} {reason}", f"{detail}\n\nRun: {run_url()}")
