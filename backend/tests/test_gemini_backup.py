"""Backup Gemini key: when the main key is out of quota / not allowed / invalid / Gemini has a server error,
the same request goes once to GEMINI_API_KEY_BACKUP. Gemini is faked; no real key or network is used.
Run: pytest -q tests/test_gemini_backup.py"""
import json
import logging
import os
import tempfile

os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db"))
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-123")

import httpx
import pytest

from app.core.config import settings
from app.translation import gemini_client

PRIMARY = "primary-test-key-123"
BACKUP = "backup-test-key-456"


def ok(payload: dict) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}]})


def fake_gemini(answers: dict[str, list]):
    """answers: key -> list of responses (or exceptions) returned in order. Records which keys were used."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["x-goog-api-key"]
        assert "key=" not in str(request.url)            # the key is never in the URL
        calls.append(key)
        nxt = answers[key].pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", PRIMARY)
    monkeypatch.setattr(settings, "GEMINI_API_KEY_BACKUP", BACKUP)
    monkeypatch.setattr(gemini_client, "BACKOFF_SECONDS", 0)


def test_primary_works_backup_not_touched():
    client, calls = fake_gemini({PRIMARY: [ok({"a": 1})], BACKUP: []})
    assert gemini_client.generate_json("hi", client=client) == {"a": 1}
    assert calls == [PRIMARY]


@pytest.mark.parametrize("status", [429, 401, 403])
def test_quota_or_permission_switches_to_backup(status, caplog):
    client, calls = fake_gemini({PRIMARY: [httpx.Response(status)], BACKUP: [ok({"a": 2})]})
    with caplog.at_level(logging.INFO, logger="candorify.gemini"):
        assert gemini_client.generate_json("hi", client=client) == {"a": 2}
    assert calls == [PRIMARY, BACKUP]
    text = caplog.text
    assert "primary key failed" in text and "using the backup key" in text
    assert PRIMARY not in text and BACKUP not in text          # never log the keys themselves


def test_invalid_key_400_switches_but_other_400_does_not():
    bad_key = httpx.Response(400, json={"error": {"status": "INVALID_ARGUMENT", "message": "API key not valid.",
                                                  "details": [{"reason": "API_KEY_INVALID"}]}})
    client, calls = fake_gemini({PRIMARY: [bad_key], BACKUP: [ok({"a": 3})]})
    assert gemini_client.generate_json("hi", client=client) == {"a": 3}
    assert calls == [PRIMARY, BACKUP]

    bad_request = httpx.Response(400, json={"error": {"status": "INVALID_ARGUMENT", "message": "prompt too long"}})
    client, calls = fake_gemini({PRIMARY: [bad_request], BACKUP: [ok({"a": 4})]})
    with pytest.raises(gemini_client.GeminiUnavailable):
        gemini_client.generate_json("hi", client=client)
    assert calls == [PRIMARY]                                  # the backup key wouldn't fix a bad request


def test_server_error_retries_primary_then_backup_once():
    client, calls = fake_gemini({PRIMARY: [httpx.Response(503), httpx.Response(500)], BACKUP: [ok({"a": 5})]})
    assert gemini_client.generate_json("hi", client=client) == {"a": 5}
    assert calls == [PRIMARY, PRIMARY, BACKUP]


def test_both_keys_fail_raises_so_callers_fall_back(caplog):
    client, calls = fake_gemini({PRIMARY: [httpx.Response(429)], BACKUP: [httpx.Response(429)]})
    with caplog.at_level(logging.WARNING, logger="candorify.gemini"):
        with pytest.raises(gemini_client.GeminiUnavailable) as exc:
            gemini_client.generate_json("hi", client=client)
    assert calls == [PRIMARY, BACKUP]                          # the backup gets exactly one try
    assert "primary: HTTP 429" in str(exc.value) and "backup: HTTP 429" in str(exc.value)
    assert "backup key failed too" in caplog.text


def test_network_trouble_does_not_switch():
    client, calls = fake_gemini({PRIMARY: [httpx.ConnectTimeout("t"), httpx.ConnectTimeout("t")],
                                 BACKUP: [ok({"a": 6})]})
    with pytest.raises(gemini_client.GeminiUnavailable):
        gemini_client.generate_json("hi", client=client)
    assert calls == [PRIMARY, PRIMARY]


def test_no_backup_set_behaves_as_before(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY_BACKUP", None)
    client, calls = fake_gemini({PRIMARY: [httpx.Response(429)]})
    with pytest.raises(gemini_client.GeminiUnavailable):
        gemini_client.generate_json("hi", client=client)
    assert calls == [PRIMARY]


def test_only_backup_set_is_used(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    client, calls = fake_gemini({BACKUP: [ok({"a": 7})]})
    assert gemini_client.generate_json("hi", client=client) == {"a": 7}
    assert calls == [BACKUP]


def test_same_key_twice_is_not_retried(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY_BACKUP", PRIMARY)
    client, calls = fake_gemini({PRIMARY: [httpx.Response(429)]})
    with pytest.raises(gemini_client.GeminiUnavailable):
        gemini_client.generate_json("hi", client=client)
    assert calls == [PRIMARY]


def test_no_keys_at_all(monkeypatch):
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    monkeypatch.setattr(settings, "GEMINI_API_KEY_BACKUP", "  ")
    with pytest.raises(gemini_client.GeminiUnavailable, match="not set"):
        gemini_client.generate_json("hi")