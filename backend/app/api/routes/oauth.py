"""Sign in with Google (OpenID Connect, "authorization code" flow).

    GET /api/auth/google/login?remember_me=true   sends the browser to Google's account picker
    GET /api/auth/google/callback                 Google sends the browser back here

On success the browser goes to the website (bill.html) with the Candorify login token in the URL #fragment,
which main.js stores and removes from the address bar. Fragments are never sent to any server.

Accounts: the Google account's email must be verified by Google. If a Candorify account with that email
already exists it is used (same checks, same plan); otherwise a new account is made. A Google-made account
has no password (a random one is stored, so password login simply fails).

Safety: a signed, 10-minute `state` value plus a matching cookie stop anyone from finishing a sign-in that
this browser didn't start. The id_token comes straight from Google's token endpoint over HTTPS with our client
secret, and its issuer, audience, expiry, nonce and email_verified are all checked.
"""
import base64
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.security import create_access_token, hash_password
from app.models.user import create_user, get_user_by_email

log = logging.getLogger("candorify.oauth")
router = APIRouter(prefix="/api/auth/google", tags=["auth"])

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"accounts.google.com", "https://accounts.google.com"}
STATE_PURPOSE = "google_state"
STATE_MINUTES = 10
COOKIE = "candorify_google"
TIMEOUT_SECONDS = 15

NOT_SET_UP = "Google sign-in isn't available right now. Please use your email and password."
FAILED = "Google sign-in didn't work. Please try again, or use your email and password."
CANCELED = "Google sign-in was canceled."
UNVERIFIED = "Your Google account's email isn't verified. Please use your email and password instead."


def enabled() -> bool:
    return bool(settings.GOOGLE_CLIENT_ID and settings.GOOGLE_CLIENT_SECRET)


def _site(page: str) -> str:
    return settings.FRONTEND_URL.rstrip("/") + "/" + page


def _back_to_signin(message: str) -> RedirectResponse:
    resp = RedirectResponse(_site("signin.html?" + urlencode({"msg": message})), status_code=303)
    resp.delete_cookie(COOKIE, path="/api/auth/google")
    return resp


def _redirect_uri(request: Request) -> str:
    # Behind Render's proxy uvicorn runs with --proxy-headers, so this is the public https:// address.
    return str(request.url_for("google_callback"))


@router.get("/login", include_in_schema=False)
def google_login(request: Request, remember_me: bool = False):
    if not enabled():
        return _back_to_signin(NOT_SET_UP)
    nonce = secrets.token_urlsafe(24)
    browser = secrets.token_urlsafe(24)
    state = jwt.encode({"purpose": STATE_PURPOSE, "rm": bool(remember_me), "nonce": nonce, "b": browser,
                        "exp": datetime.now(timezone.utc) + timedelta(minutes=STATE_MINUTES)},
                       settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    params = {"client_id": settings.GOOGLE_CLIENT_ID, "redirect_uri": _redirect_uri(request),
              "response_type": "code", "scope": "openid email profile", "state": state, "nonce": nonce,
              "prompt": "select_account"}
    resp = RedirectResponse(AUTH_URL + "?" + urlencode(params), status_code=303)
    resp.set_cookie(COOKIE, browser, max_age=STATE_MINUTES * 60, path="/api/auth/google", httponly=True,
                    secure=settings.ENV == "production", samesite="lax")
    return resp


def _claims(id_token: str) -> dict:
    """The id_token's payload. It came directly from Google's token endpoint over TLS (OpenID Connect 3.1.3.7),
    so the claims are checked here rather than the signature."""
    try:
        payload = id_token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return {}


@router.get("/callback", name="google_callback", include_in_schema=False)
def google_callback(request: Request, code: str | None = Query(default=None, max_length=2048),
                    state: str | None = Query(default=None, max_length=4096),
                    error: str | None = Query(default=None, max_length=200), db: Session = Depends(get_db)):
    if not enabled():
        return _back_to_signin(NOT_SET_UP)
    if error:
        return _back_to_signin(CANCELED if error == "access_denied" else FAILED)
    if not code or not state:
        return _back_to_signin(FAILED)
    try:
        st = jwt.decode(state, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
    except jwt.PyJWTError:
        return _back_to_signin(FAILED)
    cookie = request.cookies.get(COOKIE)
    if st.get("purpose") != STATE_PURPOSE or not cookie or not secrets.compare_digest(cookie, str(st.get("b", ""))):
        return _back_to_signin(FAILED)

    try:
        r = httpx.post(TOKEN_URL, timeout=TIMEOUT_SECONDS, data={
            "code": code, "client_id": settings.GOOGLE_CLIENT_ID, "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "redirect_uri": _redirect_uri(request), "grant_type": "authorization_code"})
    except httpx.HTTPError as exc:
        log.warning("Google token request failed: %s", exc.__class__.__name__)
        return _back_to_signin(FAILED)
    if r.status_code != 200:
        log.warning("Google token endpoint answered %s", r.status_code)
        return _back_to_signin(FAILED)
    try:
        claims = _claims(r.json().get("id_token", ""))
    except ValueError:
        claims = {}

    email = str(claims.get("email") or "").strip().lower()
    if (claims.get("iss") not in ISSUERS or claims.get("aud") != settings.GOOGLE_CLIENT_ID
            or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < time.time()
            or claims.get("nonce") != st.get("nonce") or not email):
        log.warning("Google id_token failed the checks")
        return _back_to_signin(FAILED)
    if claims.get("email_verified") is not True:
        return _back_to_signin(UNVERIFIED)

    user = get_user_by_email(db, email)
    if user is None:
        name = str(claims.get("name") or "").strip()[:255] or None
        try:
            user = create_user(db, email, hash_password(secrets.token_urlsafe(32)), name)
        except IntegrityError:          # created at the same moment by another request
            user = get_user_by_email(db, email)
            if user is None:
                return _back_to_signin(FAILED)

    token, _ = create_access_token(user.id, bool(st.get("rm")))
    fragment = urlencode({"access_token": token, "remember_me": "true" if st.get("rm") else "false"})
    resp = RedirectResponse(_site("bill.html#" + fragment), status_code=303)
    resp.delete_cookie(COOKIE, path="/api/auth/google")
    return resp