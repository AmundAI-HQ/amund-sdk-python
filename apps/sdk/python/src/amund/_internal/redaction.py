"""SDK-side PII redaction (Phase 6f Wave B G-02).

Default-on, in-process scrub of high-risk values BEFORE they leave the
customer's process for the Amund ingest endpoint. Mirrors the canonical
pattern catalogue in ``openspec/changes/phase-6f-g02-pii-redaction/design.md``
§2 — the same set is implemented in the API server and the TS SDK; the
parity-corpus test asserts byte-equal output across all three.

Public surface (re-exported from ``amund._internal``):

- ``RedactionConfig`` — immutable per-client config.
- ``redact_string(s, config)`` — pure-string redactor.
- ``PATTERN_KEYS`` — canonical list of all eight pattern keys, in stable
  iteration order (must match server + TS).
- ``MANDATORY_PATTERNS`` — keys the customer cannot disable (server enforces a
  floor; the SDK rejects attempts to disable these at construction time so the
  failure mode is loud rather than silent).
- ``DEFAULT_OFF_PATTERNS`` — keys that ship disabled by default
  (``ip_address``, ``upi_in`` and ``phone_in``).

The hook point is in ``transport.BatchTransport.track`` (and equivalent
record/span sites) — string leaves of the wire payload are walked and
redacted via ``RedactionConfig.redact_value``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any

logger = logging.getLogger("amund")

# ---------------------------------------------------------------------------
# Canonical pattern catalogue
# ---------------------------------------------------------------------------
#
# Keep this in lockstep with:
#  - apps/api/apps/core/redaction/patterns.py
#  - apps/sdk/typescript/src/_internal/redaction.ts
#
# The regex *strings* may differ syntactically across languages, but the match
# set on the parity corpus must be identical.

_SECRET_ASSIGNMENT_KEYS = (
    r"password|passwd|pwd|client[-_]?secret|secret[-_]?key|"
    r"private[-_]?key|access[-_]?key|api[-_]?key|auth[-_]?token|"
    r"access[-_]?token|refresh[-_]?token|id[-_]?token|session[-_]?token|"
    r"authorization|credentials?|"
    # A key named exactly `token`, only when its value looks like a credential:
    # 16+ characters, no spaces, with a digit. Log-prob entries use the same key
    # for words (`"token": "Hello"`), and token counts are numbers.
    r"(?<=[\"'])token(?=\\*[\"']\s*:\s*\\*[\"'](?=[^\s\"'\\]*\d)[A-Za-z0-9._~+/=-]{16})"
)
_SECRET_KEY_RE = re.compile(
    r"(?:" + _SECRET_ASSIGNMENT_KEYS + r")$",
    re.IGNORECASE,
)
_TOKEN_VALUE_RE = re.compile(r"(?=\S*\d)[A-Za-z0-9._~+/=-]{16}")


def _is_secret_entry(key: str, value: Any) -> bool:
    """True when a dict entry holds a secret, judged as the text pattern does."""
    if key.lower() == "token":
        return isinstance(value, str) and bool(_TOKEN_VALUE_RE.match(value))
    return bool(_SECRET_KEY_RE.search(key))


#: A secret-named JSON key whose value is an object or list.
SECRET_CONTAINER_RE = re.compile(
    r"(?:" + _SECRET_ASSIGNMENT_KEYS + r")(?P<quote>\\*\"|')\s*:\s*[\[{]", re.IGNORECASE
)
_JSON_TOKEN_RE = re.compile(r"\\*\"|[\[\]{}]")
#: The same for a printed Python dict: whole strings in either quote, a quote
#: that never closes, or a bracket.
_REPR_TOKEN_RE = re.compile(
    r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|[\"'\[\]{}]", re.DOTALL
)

#: The scheme word before the credential in an ``Authorization`` value. Without it
#: the value pattern takes the word and leaves the credential. Digest carries a
#: list of parts instead.
_AUTH_SCHEME = (
    r"(?:bearer\s+|(?:basic|token|api[-_]?key)[ \t]+"
    r"|digest[ \t]+(?:\w+=(?:\\*\"[^\"]*\"|[^\s,\"']+),[ \t]*)*(?=\w+=)\w+=)?"
    r"(?:[bru]{1,2}(?=[\"']))?"  # printed Python bytes: b'...'
)
#: A value inside JSON that is itself a JSON string: ``\"`` ends it, after any escaped
#: backslashes (four) or escaped quotes (three and a quote).
_NESTED_JSON_VALUE = r"\\\"(?:[^\"\\]|\\{4}|\\{3}\"|\\{2}[^\"\\])*\\\""

_PATTERN_SOURCES: dict[str, str] = {
    "api_key_prefixed": (
        # WP-12 parity with the server: ``rk_`` restricted keys, ``whsec_`` webhook
        # secrets, ``github_pat_`` fine-grained PATs and Resend keys
        # (``re_<id>_<secret>``, which must carry a digit and an uppercase letter so
        # snake_case identifiers never match). ``sk-ant-`` / ``sk-proj-`` are
        # covered by ``sk-[A-Za-z0-9_-]{20,}``. This pattern is compiled
        # case-sensitively (see ``_COMPILED``) exactly like the server's.
        r"\b(?:sk-[A-Za-z0-9_-]{20,}|sk_(?:live|test)_[A-Za-z0-9]{20,}|"
        r"rk_(?:live|test)_[A-Za-z0-9]{20,}|whsec_[A-Za-z0-9]{24,}|"
        r"github_pat_[A-Za-z0-9_]{30,}|"
        r"re_(?=[A-Za-z0-9_]{24,})(?=[A-Za-z0-9_]*\d)(?=[A-Za-z0-9_]*[A-Z])"
        r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)?|"
        r"(?:mhq|av)_(?:pk_)?[\s\S]{0,48}_[A-Fa-f0-9]{64}|"
        r"mhq_[A-Za-z0-9]{20,}|av_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{36}|gho_[A-Za-z0-9]{36}|"
        r"ghu_[A-Za-z0-9]{36}|ghs_[A-Za-z0-9]{36}|ghr_[A-Za-z0-9]{36}|"
        r"xox[bopsa]-[0-9A-Za-z\-]{10,}|"
        r"(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASCA)[0-9A-Z]{16})\b"
        # Google, GitLab, npm, Hugging Face. A lookahead, not ``\b``: these may
        # end in "-".
        r"|\b(?:AIza[0-9A-Za-z_-]{35}|glpat-[0-9A-Za-z_-]{20,}|"
        r"npm_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{30,})(?![0-9A-Za-z_-])"
        r"|https://hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9/_-]{20,}"
        # Signed URLs (AWS, Google Cloud, Azure).
        r"|\b(?:X-Amz-Signature|X-Amz-Security-Token|X-Goog-Signature)=[^&\s\"'<>\\]+"
        r"|[?&]sig=[A-Za-z0-9%/+=_-]{20,}"
        # A bare bearer token; a JWT keeps its own tag below.
        r"|\b[Bb]earer\s+(?!eyJ)(?=[A-Za-z0-9._~+/-]*\d)[A-Za-z0-9._~+/-]{20,}=*"
        r"|-----BEGIN [A-Z ]{0,30}PRIVATE KEY-----(?:[^-]|-(?!----)){0,8000}"
        r"(?:-----END [A-Z ]{0,30}PRIVATE KEY-----)?"
        # user:password@ in a URL.
        # (`http://host:3000?email=a@b.com` is a port and a query, not a password.)
        r"|\b(?!(?:http|ws)s?://[^\s:/@\"'\\]{0,128}:\d{1,5}\?[\w.\[\]-]+=)"
        r"[A-Za-z][A-Za-z0-9+.-]{1,20}://[^\s:/@\"'\\]{0,128}:"
        r"[^\s@/\"'\\]{1,256}@"
    ),
    "jwt": r"\beyJ[A-Za-z0-9_=-]{16,}\.eyJ[A-Za-z0-9_=-]{16,}\.[A-Za-z0-9_=-]{16,}\b",
    # 13-19 digit groups, optional spaces / dashes; Luhn is enforced by
    # ``_luhn_valid`` post-match.
    "credit_card": r"\b(?:\d[ -]?){12,18}\d\b",
    "email": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
    # Anchored on the left with a negative lookbehind that excludes digits and
    # phone-separator characters so a 16-digit credit-card-shaped run doesn't
    # leak its tail as a "phone" match (parity-corpus regression).
    "phone_us": (
        r"(?<![\d.\-])(?:\+?1[ \-.])?\(?[2-9]\d{2}\)?[ \-.]?\d{3}[ \-.]?\d{4}\b"
    ),
    "phone_e164": r"(?<![\d.\-])\+(?:[0-9][ \-.]?){8,14}[0-9]\b",
    "ssn_us": (r"\b(?!000|666|9\d{2})\d{3}[ \-.](?!00)\d{2}[ \-.](?!0000)\d{4}\b"),
    "ip_address": (
        r"\b(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
        r"(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}"
        # amund-agile#603: IPv6 is 8 full groups or "::"-compressed. The old
        # "2-7 groups" form matched any HH:MM:SS time ("12:00:00").
        r"|(?:[A-F0-9]{1,4}:){7}[A-F0-9]{1,4}"
        r"|(?:[A-F0-9]{1,4}:){1,7}(?::[A-F0-9]{1,4}){1,7})\b"
        # Leading "::" (::1, ::ffff:10.0.0.1): a lookbehind, as \b fails before ":".
        r"|(?<![\w:])::(?:[A-F0-9]{1,4}:){0,6}"
        r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
        r"(?:\.(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)){3}|[A-F0-9]{1,4})\b"
    ),
    # India DPDP Act 2023. Aadhaar and PAN are on by default, UPI is opt-in
    # (amund-agile#324). Aadhaar needs a valid Verhoeff checksum (``_verhoeff_valid``).
    # About 1 in 10 other 12-digit numbers pass it too, so a match may not be part of
    # a longer id, a decimal, a longer dashed number, an account id in an ARN
    # or three years in a row. [0-9], not \d: \d also takes
    # digits of other scripts, which the checksum cannot read. Both patterns may
    # follow an escaped line break, tab or character, as in JSON text.
    "aadhaar_in": (
        r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt])|(?<=\\u[0-9a-fA-F]{4}))(?<![0-9][.\-])"
        r"(?!20[0-9]{2}[ \-]20[0-9]{2}[ \-]20[0-9]{2})"
        r"[2-9][0-9]{3}(?:[ \-][0-9]{4}[ \-][0-9]{4}|[0-9]{8})"
        r"(?![A-Za-z0-9_])(?![.\-][0-9])"
    ),
    # The 4th letter is the holder type (P person, C company, H family, F firm, ...).
    "pan_in": (
        r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt])|(?<=\\u[0-9a-fA-F]{4}))"
        r"[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z](?![A-Za-z0-9_])"
    ),
    # (?a: ...) makes \b ASCII-only, as in the TypeScript SDK.
    "upi_in": (
        r"(?a:\b[A-Za-z0-9._-]+@(?:"
        r"ok(?:axis|hdfcbank|icici|sbi)|ybl|ibl|axl|paytm|upi|apl|pingpay|"
        r"icici|sbi|hdfcbank|axisbank|kotak|indus|federal|yesbank|barodampay|"
        r"aubank|idfcbank|rbl|hsbc|citi|dbs|sc|jupiteraxis|slice|ikwik|"
        r"airtel|jio|postbank|freecharge|mobikwik|amazonpay|rapl|"
        r"waaxis|wahdfcbank|waicici|wasbi|pnb|boi|cnrb|unionbank|indianbank|"
        r"kvb|sib|bandhan|equitas|mahb|tjsb|dlb|kbl|ujjivan|fbl|payzapp|"
        r"abfspay|fam|naviaxis|ptaxis|pthdfc|ptsbi|ptyes|yapl|superyes|"
        r"timecosmos|tapicici"
        r")\b(?!\.[A-Za-z]))"
    ),
    # MHQ-973 — key-context secret assignment. Every pattern above is
    # VALUE-shaped: it recognises a credential by its own format. That cannot
    # catch `password=hunter2` — `hunter2` is an ordinary word, and only the KEY
    # marks it as a secret.
    #
    # Deliberately excludes a bare `token`: this is an LLM-observability SDK, and
    # `input_tokens=100` / `max_tokens=4096` are core telemetry. Only unambiguous
    # `*_token` compounds match. No leading `\b` either, so `PGPASSWORD=` and
    # `MYSQL_PWD=` are caught; the `[=:]` anchor is what prevents false positives.
    # Indian mobile: 10 digits starting 6-9, optional +91, 91 or 0 in front, optional
    # space or dash in the middle. Opt-in: "98765 43210" is also two 5-digit numbers
    # side by side. The last part leaves the account ID of an ARN alone.
    "phone_in": (
        r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt])|(?<=\\u[0-9a-fA-F]{4}))(?<![0-9][.\-])"
        r"(?:\+?91[ \-]?|0[ \-]?)?[6-9][0-9]{4}[ \-]?[0-9]{5}"
        r"(?![A-Za-z0-9_])(?![.\-][0-9])(?!:[a-z])"
    ),
    "secret_assignment": (
        # Branch 1 (amund-agile#610): quoted key (plain, escaped or double-encoded
        # JSON / dict). Group 1 captures `<key><quote><sep><ws>` and group 2
        # captures the quote delimiter (`"`, `\"`, `\\\"`, `'`). The replacer keeps
        # group 1 and wraps `[REDACTED:secret]` in group 2 so JSON stays valid.
        # `\2[^"]*$` is a value that was cut before its closing quote.
        r"((?:(?:" + _SECRET_ASSIGNMENT_KEYS + r")|\bsecret(?=(?:\\*\"|')\s*=))"
        r"(\\*\"|')\s*[=:]\s*)"
        + _AUTH_SCHEME
        + r"(?:"
        + _NESTED_JSON_VALUE
        + r"|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|"
        r"\2[^\"]*?(?<!\\)\2|\2[^\"]*$|(?:\[REDACTED:[a-z_]+\]|[^\s\"',}\]])+)"
        r"|"
        # Branch 2: unquoted key (`password=hunter2`, `client_secret: abcd1234`,
        # `authorization: Bearer ...`). Bare `secret` requires `=`, because with
        # `:` it is more often a marker (`k8s-secret: mounted`) than an assignment.
        r"(?:(?:" + _SECRET_ASSIGNMENT_KEYS + r")\s*[=:]|\bsecret\s*=)"
        r"\s*" + _AUTH_SCHEME + r"(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|"
        r"(\\+\")[^\"]*?(?<!\\)\3|(?:\[REDACTED:[a-z_]+\]|[^\s\"',}\]])+)"
    ),
}

# Replacement labels (short keys per design.md §2 footer).
_REPLACEMENTS: dict[str, str] = {
    "api_key_prefixed": "[REDACTED:api_key]",
    "jwt": "[REDACTED:jwt]",
    "credit_card": "[REDACTED:credit_card]",
    "email": "[REDACTED:email]",
    "phone_us": "[REDACTED:phone]",
    "phone_e164": "[REDACTED:phone]",
    "ssn_us": "[REDACTED:ssn]",
    "ip_address": "[REDACTED:ip]",
    "aadhaar_in": "[REDACTED:aadhaar]",
    "pan_in": "[REDACTED:pan]",
    "upi_in": "[REDACTED:upi]",
    "phone_in": "[REDACTED:phone]",
    "secret_assignment": "[REDACTED:secret]",
}

#: Stable iteration order. Matches the server and the TS SDK.
PATTERN_KEYS: tuple[str, ...] = (
    "api_key_prefixed",
    "jwt",
    "credit_card",
    "email",
    "phone_us",
    "phone_e164",
    "ssn_us",
    "ip_address",
    "aadhaar_in",
    "pan_in",
    "upi_in",
    "phone_in",
    # Last: the value-shaped patterns above are more specific, so a JWT inside
    # `authorization: Bearer eyJ...` gets its own tag before this one runs.
    "secret_assignment",
)

#: Patterns the customer cannot disable. The server-side ingest layer applies
#: these as a floor regardless; the SDK refuses to construct a Client that
#: tries to disable them so the failure mode is loud at startup, not silent.
MANDATORY_PATTERNS: frozenset[str] = frozenset(
    {"api_key_prefixed", "jwt", "credit_card", "ssn_us"}
)

#: India PII pack (DPDP Act 2023). Aadhaar and PAN are also on by default.
INDIA_PII_PATTERNS: frozenset[str] = frozenset(
    {"aadhaar_in", "pan_in", "upi_in", "phone_in"}
)

#: Patterns that ship disabled by default. Put a key in ``redaction_extra_patterns``,
#: beside your own regexes, to turn one on (amund-agile#324).
DEFAULT_OFF_PATTERNS: frozenset[str] = frozenset({"ip_address", "upi_in", "phone_in"})

#: Cap on customer-supplied extra patterns (mirrors the server cap).
MAX_EXTRA_PATTERNS: int = 10
#: Cap on each extra pattern length in characters (mirrors the server cap).
MAX_EXTRA_PATTERN_LEN: int = 256
#: Replacement label used for any customer-supplied custom pattern.
CUSTOM_REPLACEMENT: str = "[REDACTED:custom]"

#: Maximum nesting depth walked in attribute structures. Matches the server
#: (``apps.core.redaction.services.MAX_JSON_DEPTH``) and the ingest limit: a
#: top-level value is depth 0 and a string inside 64 nested containers is depth
#: 64, which is still walked. Anything deeper is replaced by ``DEPTH_MARKER``
#: (fail closed) rather than passed through unredacted.
MAX_WALK_DEPTH: int = 64
#: Replaces a subtree nested deeper than ``MAX_WALK_DEPTH`` (same as the server).
DEPTH_MARKER: str = "[REDACTED:depth]"

# Pre-compile the canonical patterns once at module import.
# ``api_key_prefixed`` is case-sensitive, like the server's (the Resend branch
# needs a real uppercase letter; ``AKIA`` is a literal prefix).
_CASE_SENSITIVE_PATTERNS = frozenset({"api_key_prefixed", "pan_in"})
_COMPILED: dict[str, re.Pattern[str]] = {
    key: re.compile(
        _PATTERN_SOURCES[key],
        0 if key in _CASE_SENSITIVE_PATTERNS else re.IGNORECASE,
    )
    for key in PATTERN_KEYS
}


# ---------------------------------------------------------------------------
# Luhn validator (credit card)
# ---------------------------------------------------------------------------


def _luhn_valid(digits: str) -> bool:
    """Return True iff the all-digits string passes the Luhn checksum.

    Used to filter false-positive credit-card matches — random 16-digit
    sequences ("1234567890123456") fail Luhn, while real card numbers like
    "4111111111111111" pass. Length bounds (13-19) are enforced by the regex.
    """
    if not digits or not digits.isdigit():
        return False
    if len(digits) < 13 or len(digits) > 19:
        return False
    total = 0
    parity = len(digits) % 2
    for i, ch in enumerate(digits):
        d = ord(ch) - ord("0")
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


# ---------------------------------------------------------------------------
# Verhoeff validator (Indian Aadhaar)
# ---------------------------------------------------------------------------

_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def _verhoeff_valid(digits: str) -> bool:
    """Return True iff 12 decimal digits pass the Verhoeff checksum."""
    if (
        not digits
        or not digits.isdigit()
        or len(digits) != 12
        or digits[0] in ("0", "1")
    ):
        return False
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VERHOEFF_D[c][_VERHOEFF_P[i % 8][ord(ch) - ord("0")]]
    return c == 0


# ---------------------------------------------------------------------------
# RedactionConfig
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RedactionConfig:
    """Per-client redaction configuration.

    Construct via ``RedactionConfig.build(...)``; the dataclass itself is the
    immutable result of validation.
    """

    enabled: bool
    enabled_patterns: frozenset[str]
    extra_patterns: tuple[re.Pattern[str], ...] = field(default_factory=tuple)

    # ------------------------------------------------------------------ build

    @classmethod
    def build(
        cls,
        *,
        enabled: bool = True,
        disabled_patterns: list[str] | None = None,
        extra_patterns: list[str] | None = None,
    ) -> RedactionConfig:
        """Build a config from public-facing kwargs.

        Validation rules (raised as ``ValueError``):

        - Each entry in ``disabled_patterns`` must be a known pattern key.
        - No entry in ``disabled_patterns`` may be in ``MANDATORY_PATTERNS``.
        - ``extra_patterns`` is capped at ``MAX_EXTRA_PATTERNS`` entries, each
          ≤ ``MAX_EXTRA_PATTERN_LEN`` chars, and each must compile via
          ``re.compile``. Compilation failure names the offending pattern. The
          key of an opt-in built-in ("phone_in") turns that pattern on instead.
        """
        # Defensive copies so we never reflect caller mutation.
        disabled = list(disabled_patterns or [])
        extra = list(extra_patterns or [])
        opted_in = {
            e for e in extra if isinstance(e, str) and e in DEFAULT_OFF_PATTERNS
        }
        extra = [e for e in extra if not isinstance(e, str) or e not in opted_in]

        # Validate disabled list.
        for key in disabled:
            if key not in _PATTERN_SOURCES:
                raise ValueError(
                    f"redaction_disabled_patterns: unknown pattern key {key!r} "
                    f"(known: {sorted(_PATTERN_SOURCES)})"
                )
            if key in MANDATORY_PATTERNS:
                raise ValueError(
                    f"redaction pattern {key!r} cannot be disabled "
                    f"(server-side mandatory)"
                )

        # Validate extra patterns count + length + compilability.
        if len(extra) > MAX_EXTRA_PATTERNS:
            raise ValueError(
                f"redaction_extra_patterns: too many entries "
                f"({len(extra)} > {MAX_EXTRA_PATTERNS})"
            )
        compiled_extra: list[re.Pattern[str]] = []
        for pattern in extra:
            if not isinstance(pattern, str):
                raise ValueError(
                    f"redaction_extra_patterns: each entry must be a string, "
                    f"got {type(pattern).__name__}"
                )
            if len(pattern) > MAX_EXTRA_PATTERN_LEN:
                raise ValueError(
                    f"redaction_extra_patterns: pattern exceeds "
                    f"{MAX_EXTRA_PATTERN_LEN}-char cap: {pattern[:32]!r}…"
                )
            try:
                compiled_extra.append(re.compile(pattern))
            except re.error as exc:
                raise ValueError(
                    f"redaction_extra_patterns: failed to compile {pattern!r}: {exc}"
                ) from exc

        # Resolve enabled set: defaults minus disabled.
        if not enabled:
            # The built-ins are off, except the ones the caller asked for by name.
            enabled_set: frozenset[str] = frozenset(opted_in)
        else:
            defaults = set(PATTERN_KEYS) - set(DEFAULT_OFF_PATTERNS)
            enabled_set = frozenset((defaults - set(disabled)) | opted_in)

        return cls(
            enabled=enabled or bool(opted_in),
            enabled_patterns=enabled_set,
            extra_patterns=tuple(compiled_extra),
        )

    # ------------------------------------------------------------------- run

    def redact_string(self, value: str) -> str:
        """Apply enabled patterns + extra patterns to a string."""
        return redact_string(value, self)

    def _redact_secret_value(self, value: Any, _depth: int = 0) -> Any:
        """Redact leaves inside a container whose parent dict key names a secret."""
        if _depth > MAX_WALK_DEPTH:
            return DEPTH_MARKER
        if isinstance(value, dict):
            return {
                k: self._redact_secret_value(v, _depth=_depth + 1)
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [self._redact_secret_value(v, _depth=_depth + 1) for v in value]
        if isinstance(value, tuple):
            return tuple(self._redact_secret_value(v, _depth=_depth + 1) for v in value)
        if value is None or isinstance(value, bool):
            return value
        return _REPLACEMENTS["secret_assignment"]

    def redact_value(self, value: Any, _depth: int = 0) -> Any:
        """Redact an attribute value of arbitrary shape.

        - ``str`` → ``redact_string``
        - ``dict`` / ``list`` / ``tuple`` → walk (depth-bounded)
        - dict entries whose key matches ``_SECRET_ASSIGNMENT_KEYS`` (when
          ``secret_assignment`` is enabled) → recursively redact leaf values
          as ``[REDACTED:secret]`` (including nested lists/dicts)
        - everything else (numbers, booleans, ``None``, custom objects) → pass
          through unchanged
        - any node nested deeper than ``MAX_WALK_DEPTH`` → ``DEPTH_MARKER``
          (fail closed, same as the server)
        """
        if not self.enabled and not self.extra_patterns:
            return value
        if _depth > MAX_WALK_DEPTH:
            return DEPTH_MARKER
        if isinstance(value, str):
            return self.redact_string(value)
        if isinstance(value, dict):
            redact_secret_keys = (  # pragma: allowlist secret
                "secret_assignment" in self.enabled_patterns
            )
            out: dict[Any, Any] = {}
            for k, v in value.items():
                if redact_secret_keys and isinstance(k, str) and _is_secret_entry(k, v):
                    out[k] = self._redact_secret_value(v, _depth=_depth + 1)
                else:
                    out[k] = self.redact_value(v, _depth=_depth + 1)
            return out
        if isinstance(value, list):
            return [self.redact_value(v, _depth=_depth + 1) for v in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(v, _depth=_depth + 1) for v in value)
        return value


#: Module-level "redact nothing" config. Constructed once for cheap re-use by
#: clients that opt out entirely so we don't pay validation cost per call.
DISABLED_CONFIG: RedactionConfig = RedactionConfig(
    enabled=False, enabled_patterns=frozenset(), extra_patterns=()
)


# ---------------------------------------------------------------------------
# redact_string — pure utility, used by tests + the parity corpus
# ---------------------------------------------------------------------------


_BARE_TEN_DIGITS_RE = re.compile(r"[0-9]{10}")
# Amazon order numbers. The first ten digits read as a phone number.
_AMAZON_ORDER_RE = re.compile(
    r"(?<![0-9+.\-])[0-9]{3}-[0-9]{7}-[0-9]{7}(?![0-9]|[.\-][0-9])"
)
# Prefix and length of the card networks, checked after Luhn: one in ten long
# numbers passes Luhn by chance. The TypeScript SDK has the same list.
_CARD_FORMAT_RE = re.compile(
    r"4(?:[0-9]{15}|[0-9]{18})"  # Visa
    # Mastercard
    r"|(?:5[1-5][0-9]{2}|222[1-9]|22[3-9][0-9]|2[3-6][0-9]{2}|27[01][0-9]|2720)[0-9]{12}"
    r"|3[47][0-9]{13}"  # American Express
    r"|3(?:0[0-5]|09|[689][0-9])[0-9]{11}(?:[0-9]{2})?"  # Diners Club
    # Discover, UnionPay, RuPay, JCB, Mir
    r"|(?:6[025][0-9]{2}|64[4-9][0-9]|8[12][0-9]{2}|508[0-9]|35(?:2[89]|[3-8][0-9])|220[0-4])[0-9]{12,15}"
    r"|(?:5018|5020|5038|5893|6304|6759|676[1-3])[0-9]{12,15}"  # Maestro
)


def _keep_bare_ten_digits(match: re.Match[str]) -> str:
    text = match.group(0)
    if _BARE_TEN_DIGITS_RE.fullmatch(text):
        return text
    return _REPLACEMENTS["phone_us"]


def _keep_unless_card_format(match: re.Match[str]) -> str:
    digits = re.sub("[^0-9]", "", match.group(0))
    if _CARD_FORMAT_RE.fullmatch(digits):
        return _credit_card_sub(match)
    return match.group(0)


def redact_record_key(value: str, config: RedactionConfig) -> str:
    """Redact a record key value, leaving order numbers as they are.

    Order numbers can look like US phone numbers or pass the card check, and
    replacing them turned different orders into the same text. Kept: a plain
    10-digit number, an Amazon order number, and a long number without the prefix
    and length of a real card. Everything else is still removed: phone numbers
    written with ``+``, spaces or punctuation, cards, SSNs, emails, secrets and
    the customer's own patterns.
    """
    return redact_string(value, config, record_key=True)


def id_config(config: RedactionConfig) -> RedactionConfig:
    """The patterns for ID fields: an order number can look like an Aadhaar or a PAN."""
    return replace(
        config, enabled_patterns=config.enabled_patterns - INDIA_PII_PATTERNS
    )


_warned_record_key_types: set[str] = set()
_MAX_RECORD_KEY_WARNINGS = 20


def warn_record_key_redacted(key_type: str) -> None:
    """Once per key type. Names the type, never the value."""
    if (
        key_type in _warned_record_key_types
        or len(_warned_record_key_types) >= _MAX_RECORD_KEY_WARNINGS
    ):
        return
    _warned_record_key_types.add(key_type)
    logger.warning(
        "amund: record key %r holds a value that redaction changed, so Amund can't use "
        "it to link this run to its record. Use an ID that doesn't look like a card "
        "or Social Security number, a formatted phone number, an email or a secret.",
        key_type,
    )


def redact_attr_text(value: str, config: RedactionConfig) -> str:
    """Redact text that may be JSON, keeping JSON readable."""
    redacted = _redact_text(value, config)
    if redacted == value or value[:1] not in ("{", "["):
        return redacted
    redacted = quote_markers(redacted)
    if _is_json(redacted) or not _is_json(value):
        return redacted
    # A match took part of an escape: in ``\na@b.com`` the email pattern takes the "n".
    # Redact those strings unescaped, then the whole text again, so nothing is missed.
    again = quote_markers(_redact_text(_redact_escaped(value, config), config))
    if not _is_json(again):
        again = quote_markers(_BROKEN_ESCAPE.sub(r"\1", again))
    return again if _is_json(again) else redacted


_ESCAPED_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"')
_SHORT_ESCAPE = re.compile(r"\\[^u]")
#: The start of an escape whose end a marker replaced, after any whole ``\\`` pairs.
_BROKEN_ESCAPE = re.compile(
    r"(?<!\\)((?:\\\\)*)\\(?:u[0-9a-fA-F]{0,3})?(?=\[REDACTED:)"
)


def _redact_escaped(text: str, config: RedactionConfig) -> str:
    """Redact each JSON string that has an escape such as ``\\n``, without its escapes.

    Not one with only ``\\u00e9`` escapes: the text patterns remove more there, because
    no word starts right after an accented letter.
    """
    keep_ascii = text.isascii()

    def one(match: re.Match[str]) -> str:
        if not _SHORT_ESCAPE.search(match[0]):
            return match[0]
        plain = json.loads(match[0])
        redacted = config.redact_string(plain)
        if redacted == plain:
            return match[0]
        return json.dumps(redacted, ensure_ascii=keep_ascii)

    return _ESCAPED_STRING.sub(one, text)


def _redact_text(value: str, config: RedactionConfig) -> str:
    if value[:1] in ("{", "[") and SECRET_CONTAINER_RE.search(value):
        # A JSON payload: walk it, so everything under a key such as
        # "credentials" goes. Matching that key in the text would replace
        # only the opening brace and leave the contents behind.
        with contextlib.suppress(ValueError, TypeError, RecursionError):
            parsed = json.loads(value)
            walked = config.redact_value(parsed)
            if walked != parsed:
                value = json.dumps(walked, ensure_ascii=value.isascii())
            config = replace(
                config,
                enabled_patterns=config.enabled_patterns - {"secret_assignment"},
            )
    return config.redact_string(value)


def redact_event(event: Any, config: RedactionConfig) -> Any:
    """Redact one JSON transport event. ID fields follow the OTLP exporter's rules."""
    redacted = config.redact_value(event)
    if not (config.enabled_patterns or config.extra_patterns):
        return redacted
    entries = event.get("traces") if isinstance(event, dict) else None
    for i, entry in enumerate(entries if isinstance(entries, list) else ()):
        trace = entry.get("trace") if isinstance(entry, dict) else None
        if isinstance(trace, dict):
            redacted["traces"][i]["trace"].update(
                _redact_trace_ids(trace, id_config(config))
            )
            if "success_source" in trace:
                # A fixed word the API checks; a rewritten one is refused.
                redacted["traces"][i]["trace"]["success_source"] = trace[
                    "success_source"
                ]
    return redacted


def _redact_trace_ids(trace: dict[str, Any], config: RedactionConfig) -> dict[str, Any]:
    """The ID fields of one trace, redacted from the values the caller set."""
    out: dict[str, Any] = {}
    for name in ("user_id", "thread_id", "process_id"):
        value = trace.get(name)
        if value is not None:
            text = str(value)  # a caller can pass a number
            changed = redact_attr_text(text, config)
            out[name] = value if changed == text else changed
    metadata = trace.get("user_metadata")
    if metadata and isinstance(metadata, dict):
        out["user_metadata"] = _redact_user_metadata(metadata, config)
    keys = trace.get("record_keys")
    if isinstance(keys, dict):
        out["record_keys"] = {
            k: redact_record_key(v, config) if isinstance(v, str) else v
            for k, v in keys.items()
        }
        for k, v in keys.items():
            if out["record_keys"][k] != v:
                warn_record_key_redacted(k)
    return out


def _redact_user_metadata(
    metadata: dict[Any, Any], config: RedactionConfig
) -> dict[Any, Any]:
    """As JSON text, like the exporter, so names are redacted as well as values."""
    with contextlib.suppress(ValueError, TypeError, RecursionError):
        text = json.dumps(metadata, default=str, ensure_ascii=False)
        redacted = redact_attr_text(text, config)
        if redacted == text:
            return metadata
        parsed = json.loads(redacted)
        if isinstance(parsed, dict):
            return parsed
    # Redaction removed part of the JSON syntax, such as the "n" of a line break.
    return {config.redact_value(k): v for k, v in config.redact_value(metadata).items()}


def redact_string(s: str, config: RedactionConfig, *, record_key: bool = False) -> str:
    """Apply ``config``'s enabled patterns to ``s``, returning the redacted
    string.

    Iteration order is the canonical ``PATTERN_KEYS`` order. Built-in patterns
    run before customer-supplied extra patterns so the customer's regex sees
    text after the high-risk replacements have already happened.
    """
    if not s:
        return s

    out = s
    if config.enabled_patterns:
        for key in PATTERN_KEYS:
            if key not in config.enabled_patterns:
                continue
            compiled = _COMPILED[key]
            replacement = _REPLACEMENTS[key]
            # Only the digit-run patterns are kept off identifiers; key/token
            # patterns always see the full text.
            shielded, protected = (
                _shield_ids(out, record_key)
                if key in _ID_SHIELDED_PATTERNS
                else (out, [])
            )
            if key == "credit_card":
                shielded = compiled.sub(
                    _keep_unless_card_format if record_key else _credit_card_sub,
                    shielded,
                )
            elif key == "aadhaar_in":
                shielded = _sub_aadhaar(shielded)
            elif key == "phone_us" and record_key:
                shielded = compiled.sub(_keep_bare_ten_digits, shielded)
            elif key == "secret_assignment":
                shielded = _redact_secret_containers(shielded, replacement)
                shielded = compiled.sub(_secret_assignment_sub, shielded)
            else:
                shielded = compiled.sub(replacement, shielded)
            out = _unshield_ids(shielded, protected) if protected else shielded

    # Customer-supplied extras run last.
    for compiled in config.extra_patterns:
        out = compiled.sub(CUSTOM_REPLACEMENT, out)

    return out


# MHQ-1412: identifiers are not PII. A UUID or a long hex id (trace/span ids,
# vector-store document ids) often contains a 10+ digit run, which the phone
# and card patterns carved out of the middle (``bc41d39b-...-0c[REDACTED:phone]``),
# corrupting ids that exist to be joined on. Id-shaped tokens are set aside
# before the built-in patterns run and restored afterwards. A hex id must
# contain at least one letter, so an all-digit run (a card number) is never
# shielded. Only the digit-run patterns below are shielded: API-key, JWT and
# secret patterns always see the full text, so a key whose body is hex is
# still redacted.
_ID_SHIELDED_PATTERNS = frozenset(
    {"credit_card", "phone_us", "phone_e164", "ssn_us", "aadhaar_in", "phone_in"}
)
# Never shields part of an email address (local part or domain label), so the
# email pattern still sees the whole address.
_ID_TOKEN = re.compile(
    r"(?<![\w@.])(?:"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*[0-9])[0-9a-fA-F]{16,64}"
    r")(?![0-9A-Za-z])(?![\w.+\-]*@)(?!\.[A-Za-z]{2,})"
)
_ID_PLACEHOLDER = "\ue000amund-id-{}\ue000"
_ID_PLACEHOLDER_RE = re.compile("\ue000amund-id-(\\d+)\ue000")


def _shield_ids(s: str, record_key: bool = False) -> tuple[str, list[str]]:
    protected: list[str] = []
    if "\ue000" in s:  # never collide with caller text using the sentinel
        return s, protected

    def _sub(match: re.Match[str]) -> str:
        protected.append(match.group(0))
        return _ID_PLACEHOLDER.format(len(protected) - 1)

    out = _ID_TOKEN.sub(_sub, s)
    return (_AMAZON_ORDER_RE.sub(_sub, out) if record_key else out), protected


def _unshield_ids(s: str, protected: list[str]) -> str:
    return _ID_PLACEHOLDER_RE.sub(lambda m: protected[int(m.group(1))], s)


def _credit_card_sub(match: re.Match[str]) -> str:
    """Replace the match only if its digit-only form passes Luhn."""
    raw = match.group(0)
    digits = "".join(ch for ch in raw if ch.isdigit())
    if _luhn_valid(digits):
        return _REPLACEMENTS["credit_card"]
    return raw


_ARN_START = re.compile(r"arn:[^:\s]*:[^:\s]*:[^:\s]*:$")
_BARE_MARKER = re.compile(
    # The closing quote is optional: cut-off text must not be scanned again and again.
    r'("[^"\\]*(?:\\.[^"\\]*)*"?)|[-+.0-9eE]{0,40}(\[REDACTED:[a-z_]+\])[-+.0-9eE]{0,40}'
)


def _is_json(text: str) -> bool:
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return False
    return True


def quote_markers(text: str) -> str:
    """Make redacted JSON text readable again.

    A marker that replaced a bare number has no quotes, and the server drops a payload
    it cannot read. Text that is not JSON either way comes back as it was.
    """
    if _is_json(text):
        return text
    quoted = _BARE_MARKER.sub(lambda m: m[1] or f'"{m[2]}"', text)
    return quoted if _is_json(quoted) else text


def _sub_aadhaar(s: str) -> str:
    """Replace the 12-digit matches that pass Verhoeff.

    Not ``re.sub``: a year right before the number, as in
    ``12/05/2001 2341 2345 1235``, must not hide it. An AWS account id inside an ARN
    stays.
    """
    out: list[str] = []
    kept = pos = 0
    while match := _COMPILED["aadhaar_in"].search(s, pos):
        if _verhoeff_valid(re.sub("[^0-9]", "", match[0])) and not _ARN_START.search(
            s, max(0, match.start() - 80), match.start()
        ):
            out += (s[kept : match.start()], _REPLACEMENTS["aadhaar_in"])
            kept = pos = match.end()
        elif match[0][:2] == "20":
            pos = match.start() + 4
        else:
            pos = match.end()
    return "".join(out) + s[kept:]


def _redact_secret_containers(s: str, replacement: str) -> str:
    """Replace an object or list under a secret-named JSON key, as a whole.

    ``secret_assignment`` would take only its opening bracket and leave the
    contents. Works on text, so it also covers JSON that was shortened (no
    closing bracket: everything to the end goes) and JSON inside a JSON string.
    """
    out: list[str] = []
    pos = 0
    while match := SECRET_CONTAINER_RE.search(s, pos):
        # Backslashes before a quote at this nesting level: 0, 1, 3, ...
        level = len(match["quote"]) - 1
        depth, in_string, end = 1, False, len(s)
        is_repr = match["quote"] == "'"
        for token in (_REPR_TOKEN_RE if is_repr else _JSON_TOKEN_RE).finditer(
            s, match.end()
        ):
            text = token[0]
            if is_repr and text[0] in "'\"":
                if len(text) == 1:  # cut inside a string: the rest of the text goes
                    break
            elif text[-1] == '"':
                if (len(text) - 1) % (2 * level + 2) == level:
                    in_string = not in_string
            elif not in_string:
                depth += 1 if text in "[{" else -1
                if depth == 0:
                    end = token.end()
                    break
        quote = match["quote"]
        out += [s[pos : match.end() - 1], quote, replacement, quote]
        pos = end
    return "".join([*out, s[pos:]])


def _secret_assignment_sub(match: re.Match[str]) -> str:
    """Preserve quoted key and quote delimiters in JSON / escaped JSON."""
    prefix = match.group(1)
    if prefix is not None:
        quote = match.group(2)
        return f"{prefix}{quote}{_REPLACEMENTS['secret_assignment']}{quote}"
    return _REPLACEMENTS["secret_assignment"]


__all__ = [
    "CUSTOM_REPLACEMENT",
    "DEFAULT_OFF_PATTERNS",
    "DEPTH_MARKER",
    "DISABLED_CONFIG",
    "MANDATORY_PATTERNS",
    "MAX_EXTRA_PATTERNS",
    "MAX_EXTRA_PATTERN_LEN",
    "MAX_WALK_DEPTH",
    "PATTERN_KEYS",
    "RedactionConfig",
    "redact_string",
]


# ---------------------------------------------------------------------------
# Redact before shortening
# ---------------------------------------------------------------------------

#: Longest secret that is still recognised when it starts just before a cut.
_CUT_SLACK = 4096
#: How far past the first window to look when redaction shrinks the text.
_CUT_MAX_GROWTH = 4


def redact_for_cut(text: str, limit: int) -> str:
    """Redact text that is about to be shortened to ``limit``.

    The exporter redacts what is sent, but by then a secret split by the cut no
    longer matches its pattern. Call this only when shortening, right before the
    slice: it looks at the kept part plus ``_CUT_SLACK`` characters, and further
    (up to ``_CUT_MAX_GROWTH`` times that) only when redaction leaves less than
    ``limit``, so the cost does not grow with the payload.
    """
    from amund import tracing  # noqa: PLC0415 - tracing imports this module

    config = tracing._redaction_config  # noqa: SLF001
    if not (config.enabled or config.extra_patterns):
        return text
    size = limit + _CUT_SLACK
    max_size = size * _CUT_MAX_GROWTH
    while True:
        out = config.redact_string(text[:size])
        if size >= len(text):
            return out
        # The window's own tail may hold half a secret. Redaction can shift it
        # left, so drop it rather than rely on the caller's limit.
        out = out[: max(len(out) - _CUT_SLACK, 0)]
        if len(out) >= limit or size >= max_size:
            return out
        size *= 2
