"""Survey reminder emails, sent with Brevo's HTTP API (https://developers.brevo.com/reference/sendtransacemail).

Only the user's email address and first name go to Brevo, never anything about their bill.
Settings: EMAIL_API_KEY, EMAIL_FROM_ADDRESS (a sender verified in Brevo), EMAIL_FROM_NAME, FRONTEND_URL.
"""
import html
import logging
from datetime import timedelta

import httpx

from app.core.config import settings
from app.core.security import create_purpose_token

log = logging.getLogger("candorify.email")

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
UNSUBSCRIBE = "unsubscribe"


def email_enabled() -> bool:
    return bool(settings.EMAIL_API_KEY and settings.EMAIL_FROM_ADDRESS)


def first_name(full_name: str | None) -> str:
    parts = (full_name or "").split()
    return parts[0][:50] if parts else "there"


def frontend_link(page: str) -> str:
    return settings.FRONTEND_URL.rstrip("/") + "/" + page


def unsubscribe_link(user_id: int) -> str:
    token = create_purpose_token(user_id, UNSUBSCRIBE, timedelta(days=365))
    return frontend_link("home.html?unsubscribe=" + token)


def reminder_email(full_name: str | None, user_id: int) -> tuple[str, str, str]:
    """(subject, html, plain text) for one survey reminder."""
    name = first_name(full_name)
    update = frontend_link("profile.html#surveys")
    unsubscribe = unsubscribe_link(user_id)
    subject = f"Did your provider get back to you, {name}?"
    paragraphs = [
        f"Hi {name},",
        "A little while ago, Candorify found possible errors on your medical bill. Have you had a chance to "
        "reach out to your healthcare provider about them?",
        "If you haven't yet, we recommend contacting their billing office soon. Your Candorify letter is ready "
        "in your account if you need it.",
        "Once you've heard back, please update your survey on Candorify. It takes less than a minute and helps "
        "us show how much people are saving.",
    ]
    e = html.escape
    body_html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:16px;line-height:1.5;color:#1f2a24;'
        'max-width:560px">'
        + "".join(f"<p>{e(p)}</p>" for p in paragraphs)
        + f'<p><a href="{e(update)}" style="display:inline-block;background:#1f3a2e;color:#ffffff;'
          'text-decoration:none;padding:12px 20px;border-radius:999px">Update my survey</a></p>'
        + "<p>Every error is your money.<br>The Candorify Team</p>"
        + f'<p style="font-size:13px;color:#6b726d">Don\'t want these reminders? '
          f'<a href="{e(unsubscribe)}" style="color:#6b726d">Unsubscribe</a></p></div>'
    )
    body_text = ("\n\n".join(paragraphs) + f"\n\nUpdate my survey: {update}\n\nEvery error is your money.\n"
                 f"The Candorify Team\n\nDon't want these reminders? Unsubscribe: {unsubscribe}\n")
    return subject, body_html, body_text


def send_email(to_email: str, to_name: str | None, subject: str, body_html: str, body_text: str) -> bool:
    """Sends one email. Returns True if Brevo accepted it. Never raises: a failed email is logged and retried
    on the next run."""
    if not email_enabled():
        return False
    payload = {
        "sender": {"name": settings.EMAIL_FROM_NAME, "email": settings.EMAIL_FROM_ADDRESS},
        "to": [{"email": to_email, **({"name": to_name} if to_name else {})}],
        "subject": subject,
        "htmlContent": body_html,
        "textContent": body_text,
    }
    try:
        r = httpx.post(BREVO_URL, json=payload, timeout=15,
                       headers={"api-key": settings.EMAIL_API_KEY, "accept": "application/json"})
    except httpx.HTTPError as exc:
        log.warning("Reminder email not sent: %s", exc.__class__.__name__)
        return False
    if r.status_code >= 300:
        log.warning("Reminder email not sent: Brevo answered %s", r.status_code)
        return False
    return True