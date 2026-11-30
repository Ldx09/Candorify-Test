"""Lab test, Compare to Medicare, the Premium switch, letters without a bill, "Write it in my own words"
and Sign in with Google. FAKE data only: Gemini and Google are faked, nothing leaves the machine.
Run: pytest -q tests/test_new_features.py"""
import base64
import json
import os
import tempfile
import time
import uuid
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-123")

import httpx
import pytest
from fastapi.testclient import TestClient

import server
from app.api.routes import oauth
from app.core.config import settings
from app.letters import rewrite as rewrite_mod
from app.services import lab_test, medicare
from app.services.email import reminder_email
from app.translation import gemini_client


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app) as c:
        yield c


@pytest.fixture(autouse=True)
def defaults(monkeypatch):
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", False)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", None)
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", None)
    monkeypatch.setattr(settings, "FRONTEND_URL", "https://example.github.io/site/frontend")
    lab_test.clear_cache()
    yield


def signup(client, email=None):
    email = email or f"user-{uuid.uuid4().hex[:10]}@example.com"
    r = client.post("/api/auth/register", json={"email": email, "password": "password123"})
    assert r.status_code == 201, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def sample_bill(client, h, sample_id="BILL-001"):
    r = client.post("/api/upload/sample", json={"sample_id": sample_id}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["bill"]["id"], r.json()["flags"]["flags"]


# ---------- lab test ----------

def test_lab_test_scores_fresh_made_up_bills(client):
    r = client.get("/api/stats/lab-test")
    assert r.status_code == 200
    d = r.json()
    assert d["bills_evaluated"] == 100 and d["clean_bills"] == 20
    assert d["true_positives"] + d["false_negatives"] == d["mistakes_planted"] == 100
    assert 0 <= d["recall"] <= 1 and 0 <= d["precision"] <= 1 and 0 <= d["false_positive_rate"] <= 1
    assert d["meets_target"] == (d["recall"] >= 0.95 and d["false_positive_rate"] < 0.05)


def test_lab_test_is_reproducible_with_a_seed():
    assert lab_test.run(seed=7) == lab_test.run(seed=7)
    assert lab_test.run(seed=7)["mistakes_planted"] == 100


# ---------- reminder email wording ----------

def test_reminder_email_does_not_promise_a_saved_letter():
    subject, html_body, text = reminder_email("Ana Diaz", 1)
    assert "letter is ready" not in text and "found possible errors" not in text
    assert "Letters page" in text and "Ana" in subject


# ---------- Premium switch ----------

def test_premium_features_flag_on_me(client, monkeypatch):
    h = signup(client)
    assert client.get("/api/me", headers=h).json()["premium_features"] is False
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", True)
    assert client.get("/api/me", headers=h).json()["premium_features"] is True


# ---------- Compare to Medicare ----------

def test_medicare_is_premium_only(client, monkeypatch):
    h = signup(client)
    bill_id, _ = sample_bill(client, h, "BILL-002")
    assert client.get(f"/api/bills/{bill_id}/medicare", headers=h).status_code == 402
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", True)
    r = client.get(f"/api/bills/{bill_id}/medicare", headers=h)
    assert r.status_code == 200
    d = r.json()
    assert d["listed"] >= 1 and "Medicare" in d["disclaimer"] and "PPRRVU" in d["source"]
    for line in d["lines"]:
        if line["medicare_rate"] is None:
            assert line["ratio"] is None
        else:
            expected = (Decimal(line["charged_unit_price"]) / Decimal(line["medicare_rate"])).quantize(Decimal("0.1"))
            assert Decimal(line["ratio"]) == expected


def test_medicare_only_for_own_bills(client, monkeypatch):
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", True)
    owner, other = signup(client), signup(client)
    bill_id, _ = sample_bill(client, owner)
    assert client.get(f"/api/bills/{bill_id}/medicare", headers=other).status_code == 404


def test_medicare_prices_come_from_the_cms_files():
    # Spot checks against the official 2026 files: PFS (total RVUs x 33.4009) and the lab fee schedule.
    assert medicare.price_for("99213") == (Decimal("95.19"), "PFS")
    assert medicare.price_for("71046-26") == (Decimal("33.07"), "PFS")      # modifier ignored, global price
    assert medicare.price_for("85025") == (Decimal("7.77"), "CLFS")
    assert medicare.price_for("0120") is None                                 # hospital revenue code: not listed


# ---------- letters ----------

def test_letters_page_works_without_a_bill(client):
    h = signup(client)
    r = client.post("/api/letters", json={"letter_type": "request", "patient_name": "Jane Roe"}, headers=h)
    assert r.status_code == 200 and "Jane Roe" in r.json()["text"]
    r = client.post("/api/letters", json={"letter_type": "dispute", "items": [
        {"code": "85025", "description": "Blood test", "note": "This shows up twice."}]}, headers=h)
    assert r.status_code == 200
    text = r.json()["text"]
    assert "1. Blood test (code 85025)." in text and "This shows up twice." in text and "found 1 item" in text
    assert client.post("/api/letters", json={"letter_type": "dispute"}, headers=h).status_code == 422
    assert client.post("/api/letters", json={"letter_type": "dispute", "flag_ids": [1]}, headers=h).status_code == 422


def test_dispute_letter_lists_flags_then_website_items(client):
    h = signup(client)
    bill_id, flags = sample_bill(client, h)
    body = {"letter_type": "dispute", "bill_id": bill_id, "flag_ids": [f["id"] for f in flags],
            "items": [{"description": "A service you don't remember", "note": "I don't remember getting this."}]}
    r = client.post("/api/letters", json=body, headers=h)
    assert r.status_code == 200
    d = r.json()
    assert d["flag_count"] == len(flags) + 1
    assert f"{len(flags) + 1}. A service you don't remember." in d["text"]
    # only the website's own items, no server flags
    r = client.post("/api/letters", json={"letter_type": "dispute", "bill_id": bill_id, "flag_ids": [],
                                          "items": body["items"]}, headers=h)
    assert r.status_code == 200 and r.json()["text"].count("\n1. ") == 1


def test_rewrite_is_premium_only(client):
    h = signup(client)
    r = client.post("/api/letters", json={"letter_type": "request", "rewrite": True}, headers=h)
    assert r.status_code == 402


def _letter_part(prompt: str) -> str:
    return prompt.split("LETTER:\n", 1)[1]


def test_rewrite_keeps_facts_and_hides_personal_details(client, monkeypatch):
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", True)
    h = signup(client)
    bill_id, flags = sample_bill(client, h)
    seen = {}

    def fake(prompt, **kw):
        seen["prompt"] = prompt
        return {"text": _letter_part(prompt).replace("To the Billing Department,", "Hello,")}

    monkeypatch.setattr(gemini_client, "generate_json", fake)
    body = {"letter_type": "dispute", "bill_id": bill_id, "flag_ids": [f["id"] for f in flags], "rewrite": True,
            "patient_name": "Jane Roe", "account_number": "ACC-12345", "patient_address": "1 Main St"}
    d = client.post("/api/letters", json=body, headers=h).json()
    assert d["rewritten"] is True and "Hello," in d["text"]
    assert "Jane Roe" in d["text"] and "ACC-12345" in d["text"] and "1 Main St" in d["text"]
    assert "Jane Roe" not in seen["prompt"] and "ACC-12345" not in seen["prompt"] and "1 Main St" not in seen["prompt"]


@pytest.mark.parametrize("change", [
    lambda t: t.replace("$", "USD "),                       # amounts changed
    lambda t: t.replace("2.", "Second,", 1),                # a numbered item lost
    lambda t: t + "\nYou also owe me $500.00.",             # a new amount added
    lambda t: t[: len(t) // 3],                             # half the letter missing
])
def test_rewrite_falls_back_when_any_fact_changes(client, monkeypatch, change):
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", True)
    h = signup(client)
    bill_id, flags = sample_bill(client, h)
    monkeypatch.setattr(gemini_client, "generate_json", lambda prompt, **kw: {"text": change(_letter_part(prompt))})
    body = {"letter_type": "dispute", "bill_id": bill_id, "flag_ids": [f["id"] for f in flags], "rewrite": True}
    d = client.post("/api/letters", json=body, headers=h).json()
    standard = client.post("/api/letters", json={**body, "rewrite": False}, headers=h).json()["text"]
    assert d["rewritten"] is False and d["note"] == rewrite_mod.KEPT_NOTE and d["text"] == standard


def test_rewrite_when_gemini_is_down(client, monkeypatch):
    monkeypatch.setattr(settings, "PREMIUM_FOR_EVERYONE", True)
    h = signup(client)

    def down(prompt, **kw):
        raise gemini_client.GeminiUnavailable("no key")

    monkeypatch.setattr(gemini_client, "generate_json", down)
    d = client.post("/api/letters", json={"letter_type": "request", "rewrite": True}, headers=h).json()
    assert d["rewritten"] is False and d["note"] == rewrite_mod.UNAVAILABLE_NOTE and "itemized bill" in d["text"]


# ---------- Sign in with Google ----------

def _id_token(**claims) -> str:
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return enc({"alg": "RS256"}) + "." + enc(claims) + ".signature"


def _google(client, monkeypatch, email, **overrides):
    """Runs login -> (fake Google) -> callback and returns the final redirect location."""
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "cid.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    client.cookies.clear()
    r = client.get("/api/auth/google/login?remember_me=true", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(oauth.AUTH_URL)
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"][0].endswith("/api/auth/google/callback") and q["scope"] == ["openid email profile"]
    claims = {"iss": "https://accounts.google.com", "aud": "cid.apps.googleusercontent.com", "exp": time.time() + 300,
              "nonce": q["nonce"][0], "email": email, "email_verified": True, "name": "Jane Q"} | overrides

    def fake_post(url, **kw):
        assert url == oauth.TOKEN_URL and kw["data"]["client_secret"] == "secret"
        return httpx.Response(200, json={"id_token": _id_token(**claims)})

    monkeypatch.setattr(oauth.httpx, "post", fake_post)
    r = client.get("/api/auth/google/callback", params={"code": "abc", "state": q["state"][0]}, follow_redirects=False)
    assert r.status_code == 303
    return r.headers["location"]


def _token(location: str) -> str:
    assert "/bill.html#" in location, location
    return parse_qs(urlparse(location).fragment)["access_token"][0]


def test_google_not_set_up_goes_back_to_sign_in(client):
    r = client.get("/api/auth/google/login", follow_redirects=False)
    assert r.status_code == 303 and "signin.html?msg=" in r.headers["location"]


def test_google_links_to_existing_account_and_creates_new_ones(client, monkeypatch):
    email = f"old-{uuid.uuid4().hex[:8]}@gmail.com"
    h = signup(client, email)
    old_id = client.get("/api/me", headers=h).json()["id"]
    tok = _token(_google(client, monkeypatch, email.upper()))
    assert client.get("/api/me", headers={"Authorization": "Bearer " + tok}).json()["id"] == old_id

    new_email = f"new-{uuid.uuid4().hex[:8]}@gmail.com"
    me = client.get("/api/me", headers={"Authorization": "Bearer " + _token(_google(client, monkeypatch, new_email))}).json()
    assert me["email"] == new_email and me["full_name"] == "Jane Q"
    # a Google-made account has no usable password
    assert client.post("/api/auth/login", json={"email": new_email, "password": "password123"}).status_code == 401


@pytest.mark.parametrize("bad", [{"email_verified": False}, {"aud": "someone-else"}, {"nonce": "wrong"},
                                 {"iss": "https://evil.example"}, {"exp": time.time() - 10}])
def test_google_rejects_bad_tokens(client, monkeypatch, bad):
    loc = _google(client, monkeypatch, f"x-{uuid.uuid4().hex[:8]}@gmail.com", **bad)
    assert "signin.html?msg=" in loc and "access_token" not in loc


def test_google_callback_needs_the_same_browser(client, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    client.cookies.clear()
    r = client.get("/api/auth/google/login", follow_redirects=False)
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]
    client.cookies.clear()                                   # a different browser finishing the sign-in
    r = client.get("/api/auth/google/callback", params={"code": "abc", "state": state}, follow_redirects=False)
    assert "signin.html?msg=" in r.headers["location"]
    # the state value is never accepted as a login token
    assert client.get("/api/me", headers={"Authorization": "Bearer " + state}).status_code == 401


def test_google_cancel(client, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_SECRET", "secret")
    r = client.get("/api/auth/google/callback", params={"error": "access_denied"}, follow_redirects=False)
    assert "canceled" in r.headers["location"]