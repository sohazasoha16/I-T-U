"""Secret detection and redaction. Plain code, no LLM, no network.

Rule 3 of CLAUDE.md: never store passwords, tokens or keys; store only pointers.
Every answer goes through `scan()` BEFORE it is saved or sent to the LLM.

What is deliberately NOT a secret: a sentence that says where a credential lives
("the licence key sits in the IT licence portal"). That is the pointer we want to keep,
so a keyword alone never triggers a redaction - there must be a credential-shaped value.

Offsets in the findings refer to the ORIGINAL text, not the redacted text.
"""
from __future__ import annotations

import re

from .models import SecretFinding, SecretScanResult

PLACEHOLDER = "[redacted:{kind}]"
_PLACEHOLDER_RE = re.compile(r"\[redacted:[a-z_]+\]")

# Characters stripped from the end of a captured value so sentence punctuation
# is not swallowed into the placeholder.
_TRAILING = ".,;:)\"'"

# Where to point instead of storing the secret itself.
_POINTERS = {
    "password": "the company password vault",
    "credentials": "the company password vault",
    "token": "the secrets manager used by the team",
    "api_key": "the secrets manager used by the team",
    "aws_key": "the secrets manager used by the team",
    "jwt": "the secrets manager used by the team",
    "private_key": "the secrets manager used by the team",
    "high_entropy": "the company password vault",
}

_KEYWORD_KINDS = {
    "password": "password", "passwords": "password", "passwd": "password",
    "pwd": "password", "pw": "password", "passphrase": "password",
    "passcode": "password", "pin": "password",
    "credential": "credentials", "credentials": "credentials",
    "token": "token", "authtoken": "token", "auth token": "token",
    "apikey": "api_key", "api key": "api_key", "accesskey": "api_key",
    "access key": "api_key", "secretkey": "api_key", "secret key": "api_key",
    "secret": "password",
}

_KEYWORDS = (
    r"passwords?|passwd|pwd|pw|passphrase|passcode|pin"
    r"|credentials?|auth[\s_-]?token|token"
    r"|api[\s_-]?key|access[\s_-]?key|secret[\s_-]?key|secret"
)

# "password is X", "pw: X", "api_key = X". The keyword must be followed by an
# assignment word or symbol, then a value that looks like a credential.
_ASSIGNMENT = re.compile(
    rf"\b(?P<kw>{_KEYWORDS})\b\s*(?:\b(?:is|was|are|were)\b|[=:])\s*(?P<value>\S{{3,}})",
    re.I,
)

# "my login for the portal is james / Winter2026!"
_PAIR = re.compile(
    r"\b(?:log\s?in|login|logon|credentials?|usernames?|user|accounts?|sign[\s-]?in)\b"
    r"[^.\n]{0,60}?\b(?:is|was|are|were|=|:)\s*"
    r"(?P<value>[\w.@+-]{2,}\s*/\s*\S{3,})",
    re.I,
)

_SHAPES: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(
        r"-----BEGIN[^-]{0,40}PRIVATE KEY-----.*?-----END[^-]{0,40}PRIVATE KEY-----", re.S)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}\b")),
    ("api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")),
    ("token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{12,}")),
    ("high_entropy", re.compile(r"\b[A-Za-z0-9+/_-]{32,}={0,2}\b")),
]


def _kind_for_keyword(kw: str) -> str:
    key = re.sub(r"[\s_-]+", " ", kw.lower()).strip()
    return _KEYWORD_KINDS.get(key) or _KEYWORD_KINDS.get(key.replace(" ", ""), "password")


def _looks_like_secret(value: str) -> bool:
    """A credential-shaped value, so ordinary prose after a keyword is left alone."""
    v = value.strip("\"'").rstrip(_TRAILING)
    if len(v) < 4 or _PLACEHOLDER_RE.search(v):
        return False
    has_digit = any(c.isdigit() for c in v)
    has_alpha = any(c.isalpha() for c in v)
    has_symbol = any(not c.isalnum() for c in v)
    mixed_case = any(c.islower() for c in v) and any(c.isupper() for c in v)
    return (has_digit and has_alpha) or has_symbol or mixed_case or len(v) >= 12


def _span(match: re.Match[str], group: str = "value") -> tuple[int, int]:
    start, end = match.span(group)
    text = match.group(group)
    while end > start and text and text[-1] in _TRAILING:
        text, end = text[:-1], end - 1
    return start, end


def _candidates(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    for match in _PAIR.finditer(text):
        if _looks_like_secret(match.group("value")):
            start, end = _span(match)
            found.append((start, end, "credentials"))
    for match in _ASSIGNMENT.finditer(text):
        if _looks_like_secret(match.group("value")):
            start, end = _span(match)
            found.append((start, end, _kind_for_keyword(match.group("kw"))))
    for kind, pattern in _SHAPES:
        for match in pattern.finditer(text):
            value = match.group(0)
            if _PLACEHOLDER_RE.search(value):
                continue
            if kind == "high_entropy" and not (
                any(c.isdigit() for c in value) and any(c.isalpha() for c in value)
            ):
                continue
            found.append((match.start(), match.end(), kind))
    return found


def scan(text: str) -> SecretScanResult:
    """Return the text with every secret replaced by a placeholder, plus what was found."""
    candidates = _candidates(text)
    # Longest span wins where two patterns overlap; earliest start first.
    candidates.sort(key=lambda c: (c[0], -(c[1] - c[0])))
    kept: list[tuple[int, int, str]] = []
    for start, end, kind in candidates:
        if kept and start < kept[-1][1]:
            continue
        kept.append((start, end, kind))

    pieces: list[str] = []
    cursor = 0
    for start, end, kind in kept:
        pieces.append(text[cursor:start])
        pieces.append(PLACEHOLDER.format(kind=kind))
        cursor = end
    pieces.append(text[cursor:])
    return SecretScanResult(
        redacted_text="".join(pieces),
        findings=[SecretFinding(kind=k, start=s, end=e) for s, e, k in kept],
    )


REVIEW_NOTE = (
    "Something in this answer looked like a credential, so it was removed before the answer "
    "was saved. Store a pointer instead, for example: the company password vault."
)


def contains_secret(text: str) -> bool:
    return bool(scan(text).findings)


def pointer_hint(result: SecretScanResult) -> str | None:
    """What to store instead: where the credential lives, never the credential."""
    if not result.findings:
        return None
    places = sorted({_POINTERS.get(f.kind, "the company password vault")
                     for f in result.findings})
    return ("That looked like a credential, so it was removed. Store a pointer instead, "
            f"for example: {', '.join(places)}.")
