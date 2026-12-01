"""Minimal client for the Gemini API (Google AI Studio), used only for wording (translations, Clara, letters).
Gemini never decides what is an error on a bill.

Two keys: GEMINI_API_KEY (primary) and GEMINI_API_KEY_BACKUP (optional). If the primary key fails with
429 (quota used up), 401/403 (key not allowed), 400 "API key not valid" or a 5xx, the same request is tried
once with the backup key. If that fails too, GeminiUnavailable is raised and the callers fall back to English
or the standard wording, as before. The log says which key was used ("primary"/"backup"), never the key itself.

The API key is sent in a header (not the URL), so it never appears in request logs.
"""
import json
import logging
import time

import httpx

from app.core.config import settings

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
RETRIES = 1                 # one extra attempt on timeouts / 5xx (primary key)
BACKOFF_SECONDS = 1.0

log = logging.getLogger("candorify.gemini")


class GeminiUnavailable(Exception):
    """No API key, network error, timeout, 4xx/5xx, or a reply that isn't the JSON we asked for."""


class _KeyFailed(Exception):
    """One key's attempt failed. `switch` is True when trying the backup key could help."""

    def __init__(self, reason: str, switch: bool):
        super().__init__(reason)
        self.reason = reason
        self.switch = switch


def _keys() -> list[tuple[str, str]]:
    """[("primary", key), ("backup", key)], without empty or duplicate keys."""
    keys: list[tuple[str, str]] = []
    for name, value in (("primary", settings.GEMINI_API_KEY), ("backup", settings.GEMINI_API_KEY_BACKUP)):
        value = (value or "").strip()
        if value and value not in {k for _, k in keys}:
            keys.append((name, value))
    return keys


def _key_problem(resp: httpx.Response) -> bool:
    """True when the reply says the key itself is the problem (quota, not allowed, invalid, or a server error)."""
    code = resp.status_code
    if code in (401, 403, 429) or code >= 500:
        return True
    if code == 400:   # Gemini answers 400 INVALID_ARGUMENT with reason API_KEY_INVALID for a bad/expired key
        try:
            return "API_KEY_INVALID" in resp.text or "API key not valid" in resp.text
        except Exception:   # unreadable body: not a key problem we can recognise
            return False
    return False


def _parse(resp: httpx.Response) -> dict:
    try:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        data = json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError):
        raise GeminiUnavailable("Gemini returned an unexpected response") from None
    if not isinstance(data, dict):
        raise GeminiUnavailable("Gemini did not return a JSON object")
    return data


def _try_key(client: httpx.Client, url: str, body: dict, key: str, retries: int) -> dict:
    """Sends the request with one key. Raises _KeyFailed if it didn't work."""
    headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
    last, switch = "unknown error", False
    for attempt in range(retries + 1):
        try:
            resp = client.post(url, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last, switch = exc.__class__.__name__, False      # network trouble: another key won't help
        else:
            if resp.status_code == 200:
                return _parse(resp)
            last, switch = f"HTTP {resp.status_code}", _key_problem(resp)
            if resp.status_code < 500:  # 400/401/403/429: retrying the same key won't help
                break
        if attempt < retries:
            time.sleep(BACKOFF_SECONDS)
    raise _KeyFailed(last, switch)


def generate_json(prompt: str, client: httpx.Client | None = None, timeout: float | None = None,
                  retries: int = RETRIES, temperature: float = 0) -> dict:
    """Sends the prompt and returns Gemini's reply parsed as a JSON object.
    `timeout` (seconds) overrides GEMINI_TIMEOUT_SECONDS, e.g. 5 for the follow-up questions."""
    keys = _keys()
    if not keys:
        raise GeminiUnavailable("GEMINI_API_KEY is not set")
    url = f"{BASE_URL}/{settings.GEMINI_MODEL}:generateContent"
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    own = client is None
    client = client or httpx.Client(timeout=timeout or settings.GEMINI_TIMEOUT_SECONDS)
    try:
        failures: list[str] = []
        for i, (name, key) in enumerate(keys):
            try:
                # the backup key gets exactly one attempt
                data = _try_key(client, url, body, key, retries if i == 0 else 0)
            except _KeyFailed as exc:
                failures.append(f"{name}: {exc.reason}")
                has_next = i + 1 < len(keys)
                if has_next and exc.switch:
                    log.warning("Gemini %s key failed (%s); trying the %s key", name, exc.reason, keys[i + 1][0])
                    continue
                if not has_next and i > 0:
                    log.warning("Gemini %s key failed too (%s); falling back", name, exc.reason)
                break
            if i > 0:
                log.info("Gemini answered using the %s key", name)
            return data
        raise GeminiUnavailable("Gemini request failed: " + "; ".join(failures))
    finally:
        if own:
            client.close()