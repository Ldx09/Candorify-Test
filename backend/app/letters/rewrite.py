"""Write it in my own words (Premium): Gemini rewrites a finished letter in a warmer, personal voice.

Safety rules:
  - The patient's name, address and account number are replaced with markers before anything is sent
    to Gemini, and put back afterwards. Gemini never sees them.
  - Gemini may only change the wording. After the rewrite we check that every dollar amount, billing code,
    line number, date, [placeholder] and marker from the standard letter is still there. If anything is
    missing (or Gemini is unavailable), the standard letter is returned unchanged with a short note.
  - The engine's findings are never changed: the letter lists the same items in the same order.
"""
import re
from dataclasses import dataclass

from app.translation import gemini_client

TIMEOUT_SECONDS = 20
MARK = "<<P{}>>"

_MONEY = re.compile(r"\$[\d,]+\.\d{2}")
_PLACEHOLDER = re.compile(r"\[[^\[\]\n]{1,80}\]")
_MARKER = re.compile(r"<<P\d+>>")
_CODE = re.compile(r"\bcode ([A-Za-z0-9]{3,7})\b")
_LINE = re.compile(r"\blines? (\d+(?:, \d+)*)")
_ISSUE_NO = re.compile(r"^\s*(\d+)\.\s", re.MULTILINE)
_DATE = re.compile(r"\b(?:January|February|March|April|May|June|July|August|September|October|November|December) "
                   r"\d{1,2}, \d{4}\b|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b")

KEPT_NOTE = "We kept the standard wording so every number on it stays exact."
UNAVAILABLE_NOTE = "The personal version isn't available right now, so here is the standard letter."


@dataclass
class Rewrite:
    text: str
    rewritten: bool
    note: str = ""


def _mask(text: str, secrets: list[str]) -> tuple[str, dict[str, str]]:
    """Replaces each personal detail with a marker (longest first, so a name inside an address still works)."""
    mapping: dict[str, str] = {}
    for value in sorted({s.strip() for s in secrets if s and s.strip()}, key=len, reverse=True):
        if value in text:
            marker = MARK.format(len(mapping) + 1)
            mapping[marker] = value
            text = text.replace(value, marker)
    return text, mapping


def _unmask(text: str, mapping: dict[str, str]) -> str:
    for marker, value in mapping.items():
        text = text.replace(marker, value)
    return text


def _facts(text: str) -> dict[str, set[str]]:
    """Everything that must survive the rewrite unchanged."""
    lines: set[str] = set()
    for group in _LINE.findall(text):
        lines.update(n.strip() for n in group.split(","))
    return {
        "money": set(_MONEY.findall(text)),
        "placeholders": set(_PLACEHOLDER.findall(text)),
        "markers": set(_MARKER.findall(text)),
        "codes": set(_CODE.findall(text)),
        "lines": lines,
        "issues": set(_ISSUE_NO.findall(text)),
        "dates": set(_DATE.findall(text)),
    }


def facts_kept(original: str, rewritten: str) -> bool:
    before, after = _facts(original), _facts(rewritten)
    for key in ("money", "placeholders", "markers", "dates"):
        if not before[key] <= after[key]:
            return False
    if any(code not in rewritten for code in before["codes"]):
        return False
    if any(not re.search(rf"\b{n}\b", rewritten) for n in before["lines"]):
        return False
    if after["money"] - before["money"]:          # no new dollar amounts
        return False
    if before["issues"] and not before["issues"] <= after["issues"]:   # every numbered issue is still listed
        return False
    return 0.5 * len(original) <= len(rewritten) <= 2.5 * len(original)


def _prompt(letter: str) -> str:
    return (
        "You help a patient write to a hospital billing office. Rewrite the letter below so it sounds like the "
        "patient wrote it personally: warm, clear, polite and firm, in plain everyday English (about an 8th-grade "
        "reading level). Write in the first person.\n\n"
        "Rules (all must be followed):\n"
        "- Keep the same layout: the sender block, the date, the recipient block, the 'Re:', 'Account number:' "
        "and 'Date(s) of service:' lines, the greeting, the body and 'Sincerely,' with the name under it.\n"
        "- Copy EXACTLY, character for character: every dollar amount, billing code, line number, quantity, date, "
        "every text in [square brackets], and every marker like <<P1>>.\n"
        "- Keep every numbered item, in the same order and with the same number (1., 2., ...). You may reword the "
        "explanation under each item, but keep all of its numbers and codes.\n"
        "- Keep the requests: review and correct the charges, send an updated itemized bill, explain in writing, "
        "put the account on hold and not send it to collections.\n"
        "- Do NOT add any new facts, amounts, dates, laws, legal threats, deadlines or medical opinions.\n"
        "- Do NOT remove anything.\n\n"
        'Reply with JSON only: {"text": "<the rewritten letter>"}\n\n'
        "LETTER:\n" + letter
    )


def rewrite_letter(letter: str, secrets: list[str]) -> Rewrite:
    """Returns the personal version, or the standard letter (rewritten=False) with a note explaining why."""
    masked, mapping = _mask(letter, secrets)
    try:
        data = gemini_client.generate_json(_prompt(masked), timeout=TIMEOUT_SECONDS, retries=1, temperature=0.4)
    except gemini_client.GeminiUnavailable:
        return Rewrite(letter, False, UNAVAILABLE_NOTE)
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return Rewrite(letter, False, UNAVAILABLE_NOTE)
    text = text.replace("\r\n", "\n").strip() + "\n"
    if not facts_kept(masked, text):
        return Rewrite(letter, False, KEPT_NOTE)
    return Rewrite(_unmask(text, mapping), True)