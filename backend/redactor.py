"""Structured secret redaction (N09-RF).

One redaction authority with per-input strategies:

- **A. structured objects**: a sensitive key's WHOLE value is replaced by a
  SafeSerializer walk (the serializer asks ``is_sensitive_key`` per key and
  replaces the value without descending).
- **B. URLs**: ``urlsplit`` + query parse + fragment parse, sensitive keys
  replaced per key (fragment that cannot be safely parsed is dropped).
- **C. header-like text**: line-based ``Authorization:`` / ``Cookie:`` /
  ``X-API-Key:`` / ``X-Auth-Token:`` handling; the whole value after the
  first colon is replaced.
- **D. generic free text**: best-effort SECONDARY defense only.  A
  token/pair scanner walks ``identifier (sep =/:) value`` pairs and redacts
  the whole structured value of a sensitive key up to the next structural
  delimiter (``} ] ) > ; , &``, quote, newline or end of string).  Evidence
  structured data must never rely on this pass alone - the structured pass
  (A) is the primary defense.

The scanner replaces the previous ever-growing single-regex approach; new
delimiter variants (``auth=Bearer SECRET}`` etc.) are handled by the
structural delimiter set instead of new regexes.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

REDACTION = "***"

_SENSITIVE_KEYS = {
    "api_key", "apikey", "auth", "authorization", "bili_jct", "cookie", "cookies",
    "buvid", "buvid3", "buvid4", "buvid_fp", "buvid_fp_plain", "b_lsid", "b_nut",
    "credential", "dedeuserid_ckmd5", "password", "passwd", "ptoken",
    "secret", "sessdata", "session", "session_id", "sessionid", "sig", "sign", "upsig",
    "signature", "stoken", "token", "web_session",
}
_SENSITIVE_PARTS = {
    "authorization", "cookie", "cookies", "credential", "password", "passwd",
    "secret", "session", "token",
}
# A key whose last normalized part is one of these is sensitive even when the
# whole key is not in _SENSITIVE_KEYS (accessToken, modelApiKey, x-api-key,
# proxyPassword, ...).  "key" only matches as a whole part: monkey / keyboard /
# keyCount never match because "key" is never their standalone part.
_SENSITIVE_SUFFIX_PARTS = {
    "apikey", "auth", "authorization", "cookie", "cookies", "credential", "key",
    "passwd", "password", "secret", "session", "sessionid", "sig", "sign",
    "signature", "token",
}

_URL_PATTERN = re.compile(r"(?i)https?://[^\s\"'<>]+")
_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z_][\w-]*(?:\[\])?")
# Header lines: ``Name: value`` at line start where Name is a header-like
# identifier.  The whole value after the colon is replaced for sensitive keys.
_HEADER_LINE_PATTERN = re.compile(r"^([ \t]*)([A-Za-z][\w-]*)([ \t]*:[ \t]*)([^\r\n]*)$")

# Structural delimiters that terminate an unquoted pair value.  Opening
# delimiters ({ [ ( <) deliberately do NOT terminate: ``auth=Bearer {SECRET}``
# must redact through the opening brace so the secret cannot leak; the
# matching closing delimiter stops the value.
_VALUE_DELIMITERS = set("}])>;,&")
_QUOTES = {'"', "'"}


def _normalize_key(key: str) -> str:
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", key).casefold()
    return re.sub(r"[^a-z0-9]+", "_", value).strip("_")


def is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(str(key) if key is not None else "")
    parts = normalized.split("_")
    return (
        normalized in _SENSITIVE_KEYS
        or bool(set(parts).intersection(_SENSITIVE_PARTS))
        or (normalized and parts[-1] in _SENSITIVE_SUFFIX_PARTS)
    )


def _redact_fragment(fragment: str) -> tuple[str, int]:
    """Fragment credentials are as dangerous as query credentials.

    A fragment that parses as query-string style (``a=1&access_token=x``) is
    redacted key by key; anything else (plain anchor, unparseable text) is
    dropped entirely so no secret can survive verbatim.
    """
    if not fragment or "=" not in fragment:
        return "", 0
    pairs = parse_qsl(fragment, keep_blank_values=True)
    if not pairs or not all(
        re.fullmatch(r"[A-Za-z0-9_.\-\[\]]*", key) for key, _ in pairs
    ):
        return "", 0
    redacted = 0
    cleaned: list[tuple[str, str]] = []
    for key, value in pairs:
        if is_sensitive_key(key):
            redacted += 1
            cleaned.append((key, REDACTION))
        else:
            cleaned.append((key, value))
    return urlencode(cleaned, doseq=True, safe="*"), redacted


def redact_url_counted(url: str) -> tuple[str, int]:
    """Strategy B: structured URL redaction; returns (text, redaction_count)."""
    try:
        parsed = urlsplit(url)
        if parsed.scheme.casefold() not in {"http", "https"}:
            return url, 0
        redacted = 0
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = "***:***@" + netloc.rsplit("@", 1)[1]
            redacted += 1
        query_pairs = []
        for key, value in parse_qsl(parsed.query, keep_blank_values=True):
            if is_sensitive_key(key):
                redacted += 1
                query_pairs.append((key, REDACTION))
            else:
                query_pairs.append((key, value))
        query = urlencode(query_pairs, doseq=True, safe="*")
        fragment, fragment_redacted = _redact_fragment(parsed.fragment)
        redacted += fragment_redacted
        return urlunsplit((parsed.scheme, netloc, parsed.path, query, fragment)), redacted
    except ValueError:
        return url, 0


def redact_url(url: str) -> str:
    text, _ = redact_url_counted(url)
    return text


def redact_headers_counted(text: str) -> tuple[str, int]:
    """Strategy C: line-based header redaction; returns (text, count)."""

    def replace(match: re.Match[str]) -> str:
        if not is_sensitive_key(match.group(2)):
            return match.group(0)
        nonlocal_line[0] += 1
        return f"{match.group(1)}{match.group(2)}{match.group(3)}{REDACTION}"

    nonlocal_line = [0]
    lines = _HEADER_LINE_PATTERN.sub(replace, text)
    return lines, nonlocal_line[0]


def _scan_pair_end(text: str, start: int) -> tuple[int, str]:
    """Scan an unquoted value from ``start`` to its structural end.

    Stops at a structural delimiter (``} ] ) > ; , &``), a quote character, a
    newline or end of string.  Whitespace INSIDE the value is preserved
    (``auth=Bearer SECRET`` is one value); opening delimiters do not stop the
    scan (see module docstring).  A ``]`` that closes a ``key[]`` bracket
    pair is part of an identifier, not a structural delimiter: it only stops
    the scan when the previous character is not ``[``.

    An ALREADY-REDACTED value (exactly the ``***`` marker followed by a
    separator) is an atomic token: it terminates the value at the marker, so
    text after a previously-redacted secret (``token=*** design``) survives
    instead of being swallowed as part of the secret's value.
    """
    if (
        text.startswith(REDACTION, start)
        and (
            start + len(REDACTION) >= len(text)
            or text[start + len(REDACTION)] in " \t,;&{[(]})>\"'\r\n"
        )
    ):
        return start + len(REDACTION), text[start:start + len(REDACTION)]
    index = start
    while index < len(text):
        char = text[index]
        if char == "]" and index > start and text[index - 1] == "[":
            index += 1
            continue
        if char in _VALUE_DELIMITERS or char in _QUOTES or char in "\r\n":
            break
        index += 1
    return index, text[start:index]


def _quoted_pair_end(text: str, start: int) -> tuple[int, int, str, int, int] | None:
    """Parse ``"key" sep "value"`` / ``'key' sep 'value'`` / mixed quotes.

    Returns (pair_end, key_end, key, value_start, value_end) with EXCLUSIVE
    bounds: ``value_end`` is the index AFTER the value token (after the
    closing quote for quoted values, after the scanned token for unquoted
    ones), and ``pair_end == value_end``.  ``value_start`` points at the
    first value byte (for quoted values: the first content byte after the
    opening quote).  Returns None when the text at ``start`` is not a quoted
    pair with a ``=``/``:`` separator.
    """
    quote = text[start]
    key_end = text.find(quote, start + 1)
    if key_end < 0:
        return None
    key = text[start + 1:key_end]
    cursor = key_end + 1
    while cursor < len(text) and text[cursor] in " \t":
        cursor += 1
    if cursor >= len(text) or text[cursor] not in "=:":
        return None
    separator_end = cursor + 1
    value_start = separator_end
    while value_start < len(text) and text[value_start] in " \t":
        value_start += 1
    if value_start >= len(text):
        return value_start, key_end, key, value_start, value_start
    if text[value_start] in _QUOTES:
        value_quote = text[value_start]
        value_content_start = value_start + 1
        closing = text.find(value_quote, value_content_start)
        if closing < 0:
            closing = len(text) - 1
        # Exclusive bounds: value_end is one past the closing quote (when the
        # closing quote is missing the pair runs to the end of the text).
        return closing + 1, key_end, key, value_content_start, closing + 1
    value_end, _ = _scan_pair_end(text, value_start)
    return value_end, key_end, key, value_start, value_end


def redact_text_counted(text: str) -> tuple[str, int]:
    """Strategy D: URL pass + header pass + token/pair scanner.

    Returns (text, redaction_count).  Best-effort for free text; structured
    data must go through the structured pass first.

    The pair scanner descends INTO non-sensitive pair values (plain or
    quoted) so a nested sensitive pair (``headers={cookies[]=SECRET}``,
    ``"headers": "auth=SECRET"``) is still caught.  Descent uses an explicit
    frame stack, never recursion, so a crafted string of 100k nested
    ``a=``-chains cannot exhaust the interpreter stack.
    """
    redacted = 0
    # Pass 1: URLs (query/fragment/userinfo handled structurally inside).
    def url_replace(match: re.Match[str]) -> str:
        nonlocal redacted
        cleaned, count = redact_url_counted(match.group(0))
        redacted += count
        return cleaned

    text = _URL_PATTERN.sub(url_replace, text)
    # Pass 2: header-like lines.
    text, header_count = redact_headers_counted(text)
    redacted += header_count
    # Pass 3: token/pair scan.  Frames: (start, end, closing suffix appended
    # when the frame completes); descending into a value pushes the outer
    # continuation first, so output order is preserved.
    pieces: list[str] = []
    frames: list[tuple[int, int, str]] = [(0, len(text), "")]
    while frames:
        start, end, closing = frames.pop()
        index = start
        descended = False
        while index < end:
            char = text[index]
            if char in _QUOTES:
                # Fast path: no closing quote anywhere in the frame means no
                # pair can start here - append the rest in one gulp so a run
                # of unmatched quotes stays linear.
                if text.find(char, index + 1, end) < 0:
                    pieces.append(text[index:end])
                    break
                parsed = _quoted_pair_end(text, index)
                if parsed is None or parsed[0] > end:
                    pieces.append(char)
                    index += 1
                    continue
                pair_end, key_end, key, value_start, value_end = parsed
                if not is_sensitive_key(key):
                    # Descend into the value so nested pairs inside it are
                    # still scanned.  Quoted values carry their closing
                    # quote as the inner frame's suffix; unquoted values
                    # (e.g. ``"headers": {nested}``) have none.
                    quoted_value = (
                        value_end > value_start
                        and text[value_end - 1] in _QUOTES
                        and value_start > 0
                        and text[value_start - 1] in _QUOTES
                    )
                    if quoted_value:
                        pieces.append(f"{char}{key}{char}{text[key_end + 1:value_start]}")
                        frames.append((pair_end, end, closing))
                        frames.append((value_start, value_end - 1, text[value_end - 1]))
                    else:
                        pieces.append(text[index:value_start])
                        frames.append((pair_end, end, closing))
                        frames.append((value_start, value_end, ""))
                    descended = True
                    break
                redacted += 1
                quoted_value = (
                    value_end > value_start
                    and text[value_end - 1] in _QUOTES
                    and value_start > 0
                    and text[value_start - 1] in _QUOTES
                )
                pieces.append(
                    f"{char}{key}{char}{text[key_end + 1:value_start]}{REDACTION}"
                    + (text[value_end - 1] if quoted_value else "")
                )
                index = pair_end
                continue
            if ("a" <= char <= "z") or ("A" <= char <= "Z") or char == "_":
                # ASCII-only identifier start: str.isalpha() would also match
                # Unicode letters, which the identifier pattern does not accept.
                match = _IDENTIFIER_PATTERN.match(text, index)
                identifier_end = match.end()
                cursor = identifier_end
                while cursor < end and text[cursor] in " \t":
                    cursor += 1
                if cursor < end and text[cursor] in "=:":
                    separator_end = cursor + 1
                    value_start = separator_end
                    while value_start < end and text[value_start] in " \t":
                        value_start += 1
                    key = text[index:identifier_end]
                    value_end, _ = _scan_pair_end(text, value_start)
                    value_end = min(value_end, end)
                    if (
                        value_end == value_start
                        and value_start < end
                        and text[value_start] in _QUOTES
                    ):
                        # The value is a quoted token (``auth="Bearer SECRET"``):
                        # the WHOLE quoted token is the value.
                        quoted_end = text.find(text[value_start], value_start + 1, end)
                        value_end = quoted_end + 1 if quoted_end >= 0 else end
                    if is_sensitive_key(key):
                        redacted += 1
                        pieces.append(f"{key}{text[cursor:value_start]}{REDACTION}")
                        index = value_end
                        continue
                    # Descend into a non-sensitive value: a nested
                    # sensitive pair inside it must still be caught.
                    pieces.append(text[index:value_start])
                    frames.append((value_end, end, closing))
                    frames.append((value_start, value_end, ""))
                    descended = True
                    break
                # An identifier without a separator contains no pair: append
                # it whole so long identifier runs stay linear.
                pieces.append(text[index:identifier_end])
                index = identifier_end
                continue
            pieces.append(char)
            index += 1
        if descended:
            continue  # the outer frame resumes after the inner frame pops
        pieces.append(closing)
    return "".join(pieces), redacted


def redact_text(text: str) -> str:
    cleaned, _ = redact_text_counted(text)
    return cleaned
