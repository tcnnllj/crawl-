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

# These are semantic field names, not words to match inside an arbitrary
# compound key.  The exact normalized-key boundary keeps status/counter
# fields such as ``authorizationStatus`` and ``tokenCount`` visible while
# still recognizing the credential fields this product actually handles.
_SENSITIVE_KEYS = {
    "access_key", "access_token", "api_key", "api_token", "apikey", "auth",
    "auth_token", "authorization", "b_lsid", "b_nut", "bearer_token", "bili_jct",
    "buvid", "buvid3", "buvid4", "buvid_fp", "buvid_fp_plain", "client_secret",
    "cookie", "cookies", "credential", "credentials", "dedeuserid_ckmd5", "key",
    "model_api_key", "my_token", "passwd", "password", "private_key", "proxy_password", "ptoken",
    "refresh_token", "secret", "secret_key", "sessdata", "session", "session_id",
    "sessionid", "set_cookie", "sig", "sign", "signature", "stoken", "token",
    "upsig", "web_session", "x_access_token", "x_api_key", "x_auth_token",
    "x_goog_api_key", "xsec_token",
}
_SENSITIVE_COMPACT_KEYS = frozenset(key.replace("_", "") for key in _SENSITIVE_KEYS)

_URL_PATTERN = re.compile(r"(?i)https?://[^\s\"'<>]+")
_IDENTIFIER_PATTERN = re.compile(r"[A-Za-z_][\w-]*(?:\[\])?")
# Header lines: ``Name: value`` at line start where Name is a header-like
# identifier.  The whole value after the colon is replaced for sensitive keys.
_HEADER_LINE_PATTERN = re.compile(r"^([ \t]*)([A-Za-z][\w-]*)([ \t]*:[ \t]*)([^\r\n]*)$")
# Diagnostics sometimes contain serialized JSON whose escape bytes have not
# been decoded yet (``{\"Authorization\": \"secret\"}``).  Match one such
# pair before the generic scanner, which intentionally treats those quotes as
# escaped content rather than pair delimiters.
_ESCAPED_SERIALIZED_PAIR_PREFIX_PATTERN = re.compile(
    r'\\"(?P<key>[A-Za-z_][\w-]*(?:\[\])?)\\"'
    r'(?P<separator>[ \t]*[=:][ \t]*)'
    r'\\"'
)

# Structural delimiters that terminate an unquoted pair value.  Opening
# delimiters ({ [ ( <) deliberately do NOT terminate: ``auth=Bearer {SECRET}``
# must redact through the opening brace so the secret cannot leak; the
# matching closing delimiter stops the value.
_VALUE_DELIMITERS = set("}])>;,&")
_QUOTES = {'"', "'"}
_REDACTED_URL = "[redacted-url]"


def _normalize_key(key: str) -> str:
    # Split both ordinary camelCase and acronym-to-word boundaries.  Without
    # the latter, ``modelAPIKey`` becomes ``model_apikey`` and silently
    # misses the exact ``model_api_key`` secret classification.
    value = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", key)
    value = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", value).casefold()
    return re.sub(r"[^a-z0-9]+", "_", value).strip("_")


def is_sensitive_key(key: str) -> bool:
    normalized = _normalize_key(str(key) if key is not None else "")
    # The compact comparison admits spelling/casing variants such as
    # ``MODELAPIKEY`` while remaining an exact semantic-key match: a status
    # or counter only matches if its complete compact name is itself listed.
    return (
        normalized in _SENSITIVE_KEYS
        or normalized.replace("_", "") in _SENSITIVE_COMPACT_KEYS
    )


def _has_invalid_percent_encoding(value: str) -> bool:
    """Reject a malformed URL component before a parser can normalize it.

    ``urllib.parse`` deliberately accepts many malformed percent escapes.
    Keeping one verbatim after a failed sanitization would be a fail-open
    secret path, so URL sanitization treats them as unsafe input instead.
    """
    for index, char in enumerate(value):
        if char != "%":
            continue
        if index + 2 >= len(value) or not all(
            part in "0123456789abcdefABCDEF" for part in value[index + 1:index + 3]
        ):
            return True
    return False


def _query_pairs(value: str) -> list[tuple[str, str]]:
    """Parse the legacy ``&``/``;`` query forms without accepting bad bytes."""
    if _has_invalid_percent_encoding(value):
        raise ValueError("invalid percent encoding")
    # A literal semicolon has historically been used as a query delimiter.
    # Treating it as data could preserve ``public=x;auth=SECRET`` verbatim.
    return parse_qsl(
        value.replace(";", "&"), keep_blank_values=True, errors="strict"
    )


def _redact_fragment(fragment: str) -> tuple[str, int]:
    """Fragment credentials are as dangerous as query credentials.

    A fragment that parses as query-string style (``a=1&access_token=x``) is
    redacted key by key; anything else (plain anchor, unparseable text) is
    dropped entirely so no secret can survive verbatim.
    """
    if not fragment or "=" not in fragment:
        return "", 0
    try:
        pairs = _query_pairs(fragment)
    except (UnicodeError, ValueError):
        return "", 1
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
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in url):
            raise ValueError("URL contains a control character")
        if _has_invalid_percent_encoding(url):
            raise ValueError("URL contains invalid percent encoding")
        parsed = urlsplit(url)
        if parsed.scheme.casefold() not in {"http", "https"}:
            raise ValueError("URL scheme is not safe to project")
        # Force urllib's lazy netloc validation now.  In particular, merely
        # calling urlsplit() does not reject a bad numeric port.
        if not parsed.hostname:
            raise ValueError("URL host is missing")
        _ = parsed.port
        redacted = 0
        netloc = parsed.netloc
        if "@" in netloc:
            netloc = "***:***@" + netloc.rsplit("@", 1)[1]
            redacted += 1
        query_pairs = []
        for key, value in _query_pairs(parsed.query):
            if is_sensitive_key(key):
                redacted += 1
                query_pairs.append((key, REDACTION))
            else:
                query_pairs.append((key, value))
        query = urlencode(query_pairs, doseq=True, safe="*")
        fragment, fragment_redacted = _redact_fragment(parsed.fragment)
        redacted += fragment_redacted
        return urlunsplit((parsed.scheme, netloc, parsed.path, query, fragment)), redacted
    except (UnicodeError, ValueError):
        # A parse failure is not evidence that an untrusted URL was safe.
        # Never preserve its original bytes in a durable/API projection.
        return _REDACTED_URL, 1


def redact_url(url: str) -> str:
    text, _ = redact_url_counted(url)
    return text


def redact_headers_counted(text: str) -> tuple[str, int]:
    """Redact sensitive headers and their obsolete folded continuations.

    Folding is not valid for new HTTP messages but can appear in captured
    diagnostics.  A continuation belongs to the preceding header, so leaving
    it untouched after redacting the first line would persist a secret.
    """
    pieces: list[str] = []
    redacted = 0
    active_sensitive_header = False
    for line in text.splitlines(keepends=True):
        if line.endswith("\r\n"):
            body, ending = line[:-2], "\r\n"
        elif line.endswith("\n") or line.endswith("\r"):
            body, ending = line[:-1], line[-1]
        else:
            body, ending = line, ""
        match = _HEADER_LINE_PATTERN.fullmatch(body)
        if match is not None:
            active_sensitive_header = is_sensitive_key(match.group(2))
            if active_sensitive_header:
                pieces.append(
                    f"{match.group(1)}{match.group(2)}{match.group(3)}{REDACTION}{ending}"
                )
                redacted += 1
            else:
                pieces.append(line)
            continue
        if active_sensitive_header and body.startswith((" ", "\t")):
            indentation = body[:len(body) - len(body.lstrip(" \t"))]
            pieces.append(f"{indentation}{REDACTION}{ending}")
            redacted += 1
            continue
        active_sensitive_header = False
        pieces.append(line)
    return "".join(pieces), redacted


def _scan_pair_end(text: str, start: int) -> tuple[int, str]:
    """Scan an unquoted value from ``start`` to its structural end.

    Stops at a structural delimiter (``} ] ) > ; , &``), an unescaped quote,
    a newline or end of string.  Whitespace INSIDE the value is preserved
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
    backslash_run = 0
    while index < len(text):
        char = text[index]
        if char == "]" and index > start and text[index - 1] == "[":
            backslash_run = 0
            index += 1
            continue
        if char in _VALUE_DELIMITERS or char in "\r\n":
            break
        if char in _QUOTES and not backslash_run % 2:
            break
        if char == "\\":
            backslash_run += 1
        else:
            backslash_run = 0
        index += 1
    return index, text[start:index]


def _folded_continuation_end(text: str, start: int, end: int) -> int:
    """Include obsolete folded header lines after a sensitive pair value."""
    index = start
    while index < end:
        if text.startswith("\r\n", index):
            line_start = index + 2
        elif text[index] in "\r\n":
            line_start = index + 1
        else:
            break
        if line_start >= end or text[line_start] not in " \t":
            break
        index = line_start
        while index < end and text[index] not in "\r\n":
            index += 1
    return index


def _find_unescaped_quote(text: str, quote: str, start: int, end: int | None = None) -> int | None:
    """Return the next quote not escaped by an odd run of backslashes."""
    escaped = False
    limit = len(text) if end is None else end
    for index in range(start, limit):
        character = text[index]
        if character == quote and not escaped:
            return index
        escaped = not escaped if character == "\\" else False
    return None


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
    key_end = _find_unescaped_quote(text, quote, start + 1)
    if key_end is None:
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
        closing = _find_unescaped_quote(text, value_quote, value_content_start)
        if closing is None:
            closing = len(text) - 1
        # Exclusive bounds: value_end is one past the closing quote (when the
        # closing quote is missing the pair runs to the end of the text).
        return closing + 1, key_end, key, value_content_start, closing + 1
    value_end, _ = _scan_pair_end(text, value_start)
    return value_end, key_end, key, value_start, value_end


def _redact_escaped_serialized_pairs_counted(text: str) -> tuple[str, int]:
    """Fail closed when a literal serialized sensitive value has unknown escapes."""
    pieces: list[str] = []
    cursor = 0
    redacted = 0
    for match in _ESCAPED_SERIALIZED_PAIR_PREFIX_PATTERN.finditer(text):
        if match.start() < cursor or not is_sensitive_key(match.group("key")):
            continue
        line_end = len(text)
        for newline in ("\r", "\n"):
            found = text.find(newline, match.end())
            if found >= 0:
                line_end = min(line_end, found)
        line_end = _folded_continuation_end(text, line_end, len(text))
        closing_quote = text.rfind('"', match.end(), line_end)
        suffix = ""
        if closing_quote >= match.end():
            trailing = text[closing_quote + 1:line_end]
            if all(character in " \t{}[]()>,;&" for character in trailing):
                suffix = trailing
        pieces.append(text[cursor:match.start()])
        pieces.append(
            f'\\"{match.group("key")}\\"{match.group("separator")}\\"{REDACTION}\\"{suffix}'
        )
        cursor = line_end
        redacted += 1
    if not redacted:
        return text, 0
    pieces.append(text[cursor:])
    return "".join(pieces), redacted


def redact_text_counted(text: str) -> tuple[str, int]:
    """Strategy D: URL, header, serialized-pair, and token/pair passes.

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
    # Pass 3: literal serialized JSON pairs with their escape bytes intact.
    text, serialized_count = _redact_escaped_serialized_pairs_counted(text)
    redacted += serialized_count
    # Pass 4: token/pair scan.  Frames: (start, end, closing suffix appended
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
                        quoted_end = _find_unescaped_quote(
                            text, text[value_start], value_start + 1, end
                        )
                        value_end = quoted_end + 1 if quoted_end is not None else end
                    if is_sensitive_key(key):
                        # A nested diagnostic can encode a folded sensitive
                        # header after a non-sensitive wrapper (for example,
                        # ``\"headers\": \"Authorization: ...\\n secret\"``).
                        value_end = _folded_continuation_end(text, value_end, end)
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
