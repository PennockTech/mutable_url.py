# Networking support

"""mutable_url library

Provides the MutableURL class for URL manipulation tasks.
 - regular constructor takes a string URL, or nothing for an empty URL
 - from_parts constructor takes named parameters to set via fields
   - MutableURL('https://www.spodhuis.org')
   - MutableURL.from_parts(host='www.spodhuis.org', scheme='https')

IDNA note: by default hostname encode/decode uses Python's stdlib 'idna'
codec, which implements IDNA2003 (RFC 3490).  For IDNA2008 (RFC 5891) -
needed for some newer TLDs and stricter validity rules - call
configure_idna() with encode/decode callables backed by the third-party
'idna' package (pip install idna).  Example:

.. code-block:: python

   import idna
   import mutable_url
   mutable_url.configure_idna(
       encode=lambda h: idna.encode(h, uts46=True).decode('ascii'),
       decode=idna.decode,
   )

   u = MutableURL('https://straße.example')

The module never imports 'idna' itself; configure_idna() is the sole
injection point for that dependency.
"""

__author__ = 'phil@pennock-tech.com (Phil Pennock)'
__credits__ = [
    'Claude Sonnet (Anthropic) — urllib.parse rewrite, IDNA/encoding logic',
]

# Uses urllib.parse (stdlib) throughout; no third-party dependencies by default.
#
# Field naming conventions supported:
#   urllib3-style      : scheme, auth, host, port, path, query, fragment
#   urllib.parse-style : hostname (≡ host but unicode/IDNA-decoded, writable),
#                        username, password (percent-decoded, writable),
#                        netloc, request_uri

import ipaddress
import re
import typing
import unicodedata
import urllib.parse
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet

QueryParamList  = list[tuple[str, str | None]]
QueryParamDict  = dict[str, str | None]
QueryParamMulti = dict[str, list[str | None]]

QueryParamListInput = Sequence[tuple[str, str | None]]
QueryParamDictInput = Mapping[str, str | None]

__all__ = []


def export(f):
    __all__.append(f.__name__)
    return f


# The version is set only in pyproject.toml; installing records it in the package
# metadata.  We look it up on demand, to keep importlib.metadata out of our import time.
__version__: str

# Hidden from type checkers, which would otherwise accept any misspelt attribute
# of this module as being a str.
if not typing.TYPE_CHECKING:
    def __getattr__(name: str) -> str:
        if name == '__version__':
            import importlib.metadata
            return importlib.metadata.version('mutable-url')
        raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


def __dir__() -> list[str]:
    # For tab completion: __getattr__ alone does not make __version__ visible.
    return sorted({*globals(), '__version__'})


# ---------------------------------------------------------------------------
# Userinfo (username / password) percent-encoding helpers
# ---------------------------------------------------------------------------

# RFC 3986 §3.2.1 — characters that may appear unencoded in userinfo:
#   unreserved  = ALPHA / DIGIT / "-" / "." / "_" / "~"
#   sub-delims  = "!" / "$" / "&" / "'" / "(" / ")" / "*" / "+" / "," / ";" / "="
# ":" additionally separates user from password, so it must be encoded within
# the username component but may appear unencoded in the password component.
_USERINFO_SAFE_USER = "-._~!$&'()*+,;="      # colon NOT safe in username
_USERINFO_SAFE_PASS = "-._~!$&'()*+,;=:"     # colon safe in password


def _encode_userinfo(value: str, *, is_password: bool = False) -> str:
    """Percent-encode a plain-text username or password for embedding in a URL."""
    safe = _USERINFO_SAFE_PASS if is_password else _USERINFO_SAFE_USER
    return urllib.parse.quote(value, safe=safe)


def _decode_userinfo(raw: str) -> str:
    """Percent-decode a raw userinfo component to a plain-text string."""
    return urllib.parse.unquote(raw)


# What is shown in place of redacted userinfo, whatever its length.
_REDACTED = '***'


def _redact_userinfo(raw: str | None, *, password_only: bool = False) -> str | None:
    """Replace a raw userinfo component, or only its password, with stars.

    Stars mean that something was there: absent components stay absent.
    """
    if not raw:
        return raw
    if not password_only:
        return _REDACTED
    username, colon, _ = raw.partition(':')
    return f'{username}:{_REDACTED}' if colon else raw


# ---------------------------------------------------------------------------
# Hostname / IDNA helpers — default IDNA2003 (stdlib) implementations
# ---------------------------------------------------------------------------

def _is_ip_literal(host: str) -> bool:
    """Return True for IPv6 bracket literals or bare IPv4 dotted-decimal.

    Only ASCII digits count: int() and str.isdigit() both accept other digits,
    such as fullwidth forms, but a host using those still needs IDNA mapping.
    """
    if not host:
        return False
    if host.startswith('['):        # IPv6: [::1]
        return True
    parts = host.rstrip('.').split('.')
    return len(parts) == 4 and all(
        p.isascii() and p.isdigit() and len(p) <= 3 and int(p) <= 255 for p in parts
    )


def _bracket_raw_ipv6(host: str | None) -> str | None:
    """Wrap a bare IPv6 address in the brackets which a URL requires.

    Anything which is not a valid bare IPv6 address passes through unchanged.
    """
    if not host or ':' not in host or host.startswith('['):
        return host
    try:
        ipaddress.IPv6Address(host)
    except ValueError:
        return host
    return f'[{host}]'


# One label of a DNS name: letters, digits, hyphens and underscores, up to 63 of
# them, without a hyphen at either end.
_DNS_LABEL = re.compile(r'(?!-)[A-Za-z0-9_-]{1,63}(?<!-)')


def _is_dns_name(host: str) -> bool:
    """Return True if an encoded host is syntactically usable as a DNS name."""
    name = host.removesuffix('.')       # fully-qualified form, "example.com."
    if len(name) > 253:
        return False
    labels = name.split('.')
    # No TLD is all digits; such a host is an IPv4 address, or an attempt at one.
    return all(map(_DNS_LABEL.fullmatch, labels)) and not labels[-1].isdigit()


def _default_encode_host(host: str) -> str:
    """Encode a unicode hostname to ASCII-Compatible Encoding.

    Raises ValueError if the hostname cannot be encoded.

    Uses IDNA2003 (Python stdlib 'idna' codec).  Replace via configure_idna()
    if you need IDNA2008.
    """
    try:
        return host.encode('idna').decode('ascii')
    except UnicodeError as e:
        raise ValueError(f'host {host!r} cannot be encoded for DNS: {e}') from e


def _default_decode_host(host: str) -> str:
    """Decode a punycode / ACE hostname to its unicode form.

    Decoding failures fall back to the original string.

    Uses IDNA2003 (Python stdlib 'idna' codec).  Replace via configure_idna()
    if you need IDNA2008.
    """
    try:
        return host.encode('ascii').decode('idna')
    except UnicodeError:
        return host


# ---------------------------------------------------------------------------
# Module-level IDNA dispatch hooks
#
# All internal code calls _encode_host / _decode_host, never the hooks
# directly, so that configure_idna() takes effect everywhere and so that the
# hooks only ever see hostnames which need converting.  Deciding that is our
# job, not the job of whoever supplies the hooks.
# ---------------------------------------------------------------------------

_idna_encode_hook: 'typing.Callable[[str], str]' = _default_encode_host
_idna_decode_hook: 'typing.Callable[[str], str]' = _default_decode_host


def _encode_host(host: str | None) -> str | None:
    """Encode a host for storage, via the hook if it is not already ASCII.

    None, the empty string, IP literals and pure-ASCII hostnames (which
    includes those already in ACE form) pass through unchanged.

    Whatever the hook does, the result is ASCII: raises ValueError otherwise.
    """
    if not host or host.isascii():
        return host
    if host.startswith('['):
        raise ValueError(f'host {host!r} is not a valid IP literal')
    encoded = _idna_encode_hook(host)
    if not encoded or not encoded.isascii():
        raise ValueError(f'host {host!r} cannot be encoded for DNS')
    # Compatibility mappings can produce URL delimiters: U+2100 becomes "a/c".
    # That would move the end of the host.  urlsplit() refuses these too.
    if any(c in encoded and c not in host for c in '/?#@:'):
        raise ValueError(f'host {host!r} contains URL delimiters once encoded')
    return encoded


def _decode_host(host: str | None) -> str | None:
    """Decode a stored host for presentation, via the hook if it has ACE labels.

    None, the empty string, IP literals and hostnames without any ``xn--``
    label pass through unchanged.
    """
    if not host or _is_ip_literal(host):
        return host
    if not any(label.startswith('xn--') for label in host.lower().split('.')):
        return host
    return _idna_decode_hook(host)


@export
def configure_idna(
    *,
    encode: 'typing.Callable[[str], str]',
    decode: 'typing.Callable[[str], str]',
) -> None:
    """Replace the module-level IDNA encode/decode hooks.

    Each hook takes a hostname string and returns a hostname string:

    - ``encode`` is given a hostname containing non-ASCII characters, and
      returns the ASCII (ACE) form.
    - ``decode`` is given a hostname with at least one ``xn--`` label, and
      returns the unicode form.

    The hooks are only called when there is something to convert.  They never
    see None, an empty string, an IP address, or a plain ASCII hostname, so
    they do not need to guard against those.

    Usage with the 'idna' package (IDNA2008):

    .. code-block:: python

        import idna
        import mutable_url

        mutable_url.configure_idna(
            encode=lambda h: idna.encode(h, uts46=True).decode('ascii'),
            decode=idna.decode,
        )

    An exception raised by a hook propagates to whoever is parsing the URL, or
    using ``host`` or ``hostname``.  The exception to this is that
    ``MutableURL.ustr()`` shows the ACE form if ``decode`` raises ValueError.

    A URL never holds a non-ASCII host, so an ``encode`` hook cannot decline by
    returning the hostname which it was given: that raises ValueError.  A
    ``decode`` hook can do so, as the default one does, to present the ACE form
    of a hostname which it cannot decode.

    This function is the *only* place where an IDNA2008 dependency is wired
    in; the module itself never imports 'idna'.
    """
    global _idna_encode_hook, _idna_decode_hook
    _idna_encode_hook = encode
    _idna_decode_hook = decode


# ---------------------------------------------------------------------------
# Display helpers, for MutableURL.ustr()
#
# The aim is text which a person can read, in which nothing is hidden and the
# URL's own delimiters are still the only things which look like them.
# ---------------------------------------------------------------------------

# A run of escapes for non-ASCII bytes, or one for an ASCII byte, or a character.
_DISPLAY_TOKEN = re.compile(
    r'(?P<high>(?:%[89A-Fa-f][0-9A-Fa-f])+)|(?P<low>%[0-7][0-9A-Fa-f])|(?P<char>.)',
    re.DOTALL,
)

# Characters which str.isprintable() accepts but which show nothing: the rest of
# Unicode's Default_Ignorable_Code_Point property, and the blank Braille pattern.
_INVISIBLE = re.compile(
    '[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180d\u180f\u2800\u3164'
    '\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]'
)

# In a hostname, punctuation and mathematical symbols can pass for the end of
# the host (U+2215 looks like "/"), so only these categories are shown ...
_HOST_CATEGORIES = ('L', 'M', 'N', 'Sc', 'So')
# ... plus the punctuation which IDNA2008 allows because languages need it ...
_HOST_PUNCTUATION = '-_\u00b7\u0375\u05f3\u05f4\u0f0b\u30fb'
# ... and without the box-drawing diagonal, a "symbol" which also looks like "/".
_HOST_LOOKALIKES = '\u2571'

# Every ASCII character which is visible.
_ASCII_GRAPHIC = ''.join(map(chr, range(0x21, 0x7f)))


def _display_text(text: str, *, decode: bool) -> str:
    """Make one URL component presentable, without changing what it means.

    If ``decode``, then percent-encoded UTF-8 is decoded where it is safe to
    show.  Escapes of ASCII always stay, since decoding those can change the
    meaning, as do those which are not UTF-8.

    Characters which are not safe to show (whitespace, controls, invisible or
    unassigned characters, and combining marks with nothing suitable to combine
    with) stay escaped, and are escaped if they were not already.
    """
    out: list[str] = []
    # Whether the last thing shown can carry a combining mark.  Without this, a
    # mark could disguise a delimiter or be drawn on an escape's last digit.
    can_combine = False

    def show(char: str, escaped: str) -> None:
        nonlocal can_combine
        safe = (
            char.isprintable()
            and char != ' '
            and not _INVISIBLE.match(char)
            and (can_combine or not unicodedata.category(char).startswith('M'))
        )
        out.append(char if safe else escaped)
        can_combine = safe and (char.isalnum() or not char.isascii())

    for token in _DISPLAY_TOKEN.finditer(text):
        raw = token[0]
        if token['char']:
            show(raw, urllib.parse.quote(raw, safe='', errors='surrogatepass'))
        elif token['low'] or not decode:
            out.append(raw)
            can_combine = False
        else:
            # Bytes which are not UTF-8 become surrogates, which never print.
            # Keep each escape as it was written, for those we do not decode.
            pos = 0
            octets = urllib.parse.unquote_to_bytes(raw)
            for char in octets.decode('utf-8', 'surrogateescape'):
                end = pos + 3 * len(char.encode('utf-8', 'surrogateescape'))
                show(char, raw[pos:end])
                pos = end
    return ''.join(out)


def _display_host(host: str) -> str:
    """Decode a stored host for display, if the result is safe to show.

    Otherwise this is the ACE form.  Unlike with ``hostname``, that includes when
    the hook raises ValueError, because the ACE form is still worth showing.
    """
    try:
        decoded = _decode_host(host) or host
    except ValueError:
        decoded = host
    if decoded != host and not (
        decoded.count('.') == host.count('.')
        and all(map(_is_host_char, decoded.replace('.', '')))
        and all(_display_text(label, decode=False) == label for label in decoded.split('.'))
    ):
        decoded = host
    return _display_text(decoded, decode=False)


def _is_host_char(char: str) -> bool:
    """Return True if a decoded hostname can show this without being misleading."""
    if char in _HOST_PUNCTUATION:
        return True
    if char.isascii():
        return char.isalnum()
    return (unicodedata.category(char).startswith(_HOST_CATEGORIES)
            and char not in _HOST_LOOKALIKES)


# ---------------------------------------------------------------------------
# Query-string parsing / serialisation helpers
# ---------------------------------------------------------------------------

def _parse_query_params(query: str | None) -> QueryParamList:
    """Parse a raw query string into an ordered list of (key, value) pairs.

    Decoding uses ``urllib.parse.unquote_plus``, which converts ``%XX``
    sequences *and* ``+`` to spaces — the standard behaviour for
    ``application/x-www-form-urlencoded`` data (HTML forms, most REST APIs).
    Use ``MutableURL.query`` when you need the raw, still-encoded string.

    Value semantics:

    * ``?flag``      → ``("flag", None)``   — no ``=`` sign at all
    * ``?flag=``     → ``("flag", "")``     — ``=`` present but value is empty
    * ``?flag=v``    → ``("flag", "v")``    — normal key-value pair
    * Empty segments (consecutive ``&`` separators) are silently skipped.
    """
    if not query:
        return []
    result: QueryParamList = []
    for part in query.split('&'):
        if not part:
            continue
        if '=' in part:
            raw_k, raw_v = part.split('=', 1)
            result.append((
                urllib.parse.unquote_plus(raw_k),
                urllib.parse.unquote_plus(raw_v),
            ))
        else:
            result.append((urllib.parse.unquote_plus(part), None))
    return result


class _QueryParamView(dict):
    """dict subclass returned by ``query_params``; subscript assignment writes back to the URL.

    This ensures that ``u.query_params['key'] = value`` actually mutates the URL
    rather than silently mutating a discarded copy.  Values are coerced to ``str``
    (or left as ``None`` to produce a valueless ``key``-only parameter).
    """

    __slots__ = ('_setter',)

    def __init__(self, setter, data: 'QueryParamDict') -> None:
        super().__init__(data)
        self._setter = setter   # callable: _set_query_params(dict)

    def __setitem__(self, key: str, value) -> None:
        coerced = None if value is None else str(value)
        super().__setitem__(key, coerced)
        self._setter(self)


def _encode_query_params(params: QueryParamListInput) -> str | None:
    """Encode a list of (key, value) pairs into a raw query string.

    Encoding uses ``urllib.parse.quote_plus``, which encodes spaces as ``+``
    and percent-encodes everything else — the inverse of ``unquote_plus``.

    * A ``None`` value produces a key-only parameter (no ``=`` sign).
    * An empty-string value produces ``key=``.
    * Returns ``None`` (not ``""``) when *params* is empty, consistent with
      how the rest of ``MutableURL`` represents absent components.
    """
    if not params:
        return None
    parts: list[str] = []
    for k, v in params:
        k_enc = urllib.parse.quote_plus(k)
        if v is None:
            parts.append(k_enc)
        else:
            parts.append(f'{k_enc}={urllib.parse.quote_plus(v)}')
    return '&'.join(parts) or None


def _query_param_names(names: object) -> frozenset[str]:
    """Check a set of query parameter names, and return them ready to compare.

    Raises TypeError for anything else.  A string would look like a collection of
    one-letter names, and an iterator would be empty the second time, and either
    would mean that we show a secret.
    """
    if not isinstance(names, AbstractSet):
        raise TypeError(f'query parameter names must be a set, not {type(names).__name__}')
    folded: set[str] = set()
    for name in names:
        if not isinstance(name, str):
            raise TypeError(f'query parameter name must be a str, not {type(name).__name__}')
        folded.add(name.casefold())
    return frozenset(folded)


def _redact_query(query: str | None, names: frozenset[str]) -> str | None:
    """Replace the values of the named parameters in a raw query string with stars.

    ``names`` are as returned by _query_param_names().  Everything else in the
    query is left exactly as it is.
    """
    if not query or not names:
        return query
    parts = query.split('&')
    for i, part in enumerate(parts):
        raw_name, equals, _ = part.partition('=')
        if equals and urllib.parse.unquote_plus(raw_name).casefold() in names:
            parts[i] = f'{raw_name}={_REDACTED}'
    return '&'.join(parts)


# ---------------------------------------------------------------------------
# Internal URL value object
# ---------------------------------------------------------------------------

class _URL:
    """Lightweight URL value object backed by individual RFC 3986 components.

    ``auth`` stores the raw percent-encoded userinfo string exactly as it
    appears in the URL (e.g. ``"user%40corp:p%40ss"``).  Callers that need
    decoded values should use MutableURL's ``username``/``password``
    properties.

    ``host`` stores the ASCII/punycode (ACE) form of the hostname so that
    ``__str__`` always produces a valid ASCII URL.  MutableURL's ``hostname``
    property handles unicode ↔ IDNA conversion for human-facing access.
    Every route to setting a host comes through here, so this is where it is
    encoded; ValueError is raised if that is not possible.
    A bare IPv6 address is stored wrapped in brackets.
    """
    __slots__ = ('scheme', 'auth', 'host', 'port', 'path', 'query', 'fragment')  # noqa: RUF023 -- the correct sort order here is the order they appear in a URL

    def __init__(self, scheme=None, auth=None, host=None, port=None,
                 path=None, query=None, fragment=None):
        self.scheme   = scheme   or None
        self.auth     = auth     or None
        self.host     = _bracket_raw_ipv6(_encode_host(host)) or None
        self.port     = int(port) if port is not None else None
        self.path     = path     or None
        self.query    = query    or None
        self.fragment = fragment or None

    @property
    def netloc(self) -> str | None:
        """Reconstructed ``[userinfo@]host[:port]`` component."""
        if not self.host:
            return None
        nl = self.host
        if self.port is not None:
            nl = f'{nl}:{self.port}'
        if self.auth:
            nl = f'{self.auth}@{nl}'
        return nl

    @property
    def request_uri(self) -> str:
        """Path and query string combined, as used in an HTTP request line."""
        uri = self.path or '/'
        if self.query:
            uri = f'{uri}?{self.query}'
        return uri

    @property
    def url(self) -> str:
        return str(self)

    def __str__(self) -> str:
        return urllib.parse.urlunsplit(urllib.parse.SplitResult(
            scheme   = self.scheme   or '',
            netloc   = self.netloc   or '',
            path     = self.path     or '',
            query    = self.query    or '',
            fragment = self.fragment or '',
        ))

    def redacted(
        self,
        *,
        password_only: bool = False,
        query_names: frozenset[str] = frozenset(),
    ) -> '_URL':
        """A copy with stars in place of secrets.

        Those are ``auth``, or only its password, and the values of the named
        query parameters; see _redact_query().
        """
        fields = {f: getattr(self, f) for f in self.__slots__}
        fields['auth'] = _redact_userinfo(self.auth, password_only=password_only)
        fields['query'] = _redact_query(self.query, query_names)
        return _URL(**fields)

    def ustr(self, *, host_only: bool) -> str:
        """Human-readable form; see MutableURL.ustr()."""
        shown = _URL()
        for field in ('scheme', 'path', 'query', 'fragment'):
            value = getattr(self, field)
            decode = field != 'scheme' and not host_only
            setattr(shown, field, value and _display_text(value, decode=decode))
        # Text before the "@" can pass for the host, so show no Unicode there.
        shown.auth = self.auth and urllib.parse.quote(
            self.auth, safe=_ASCII_GRAPHIC, errors='surrogatepass')
        # Set directly, because the constructor would encode this again.
        shown.host = self.host and _display_host(self.host)
        shown.port = self.port
        return str(shown)

    def __repr__(self) -> str:
        # Credentials must not reach logs and tracebacks by way of a repr.  Which
        # query parameters are secret is not known here, so show none of them.
        query = _REDACTED if self.query else None
        return (f'_URL(scheme={self.scheme!r}, auth={_redact_userinfo(self.auth)!r}, '
                f'host={self.host!r}, port={self.port!r}, path={self.path!r}, '
                f'query={query!r}, fragment={self.fragment!r})')


def _parse_url(u: str) -> _URL:
    """Parse a URL string into a _URL, preserving percent-encoding in auth.

    Raises ValueError if the URL is malformed.
    """
    # The errors from urllib.parse can quote the userinfo, or part of a password
    # which has an unescaped "/" and so was taken to be the port.  Ours do not
    # quote the URL.  "from None" keeps the original out of tracebacks, and so
    # out of logs, but leaves it in __context__ for debugging.
    try:
        p = urllib.parse.urlsplit(u)
    except ValueError:
        raise ValueError(
            'URL has a malformed host: either its square brackets do not hold an IP '
            'address, or it has characters which can be mistaken for URL delimiters'
        ) from None
    try:
        port = p.port       # int or None
    except ValueError:
        raise ValueError('URL has a port which is not a number from 0 to 65535') from None

    # Extract raw userinfo from netloc rather than using p.username / p.password:
    # the latter are *decoded* by urllib.parse, so reconstructing auth from them
    # would corrupt credentials containing percent-encoded characters (e.g. a
    # literal '@' encoded as '%40').
    auth = None
    if '@' in p.netloc:
        raw_userinfo, _ = p.netloc.rsplit('@', 1)
        auth = raw_userinfo or None

    # Re-wrap IPv6 addresses in brackets: urlsplit strips them from
    # p.hostname (e.g. '[::1]' in the URL becomes '::1' in p.hostname),
    # but we need brackets for correct URL reconstruction via netloc.
    host = p.hostname or None
    if host and ':' in host:
        host = f'[{host}]'

    return _URL(
        scheme   = p.scheme   or None,
        auth     = auth,
        host     = host,
        port     = port,
        path     = p.path     or None,
        query    = p.query    or None,
        fragment = p.fragment or None,
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

@export
class MutableURL:
    """Mutable URL object; every component field can be set.

    Optimised for fast lookup: every mutation of a base field reconstructs the
    internal _URL so that derived properties (netloc, url, …) remain cheap.

    Mutable fields — urllib3-style (raw/encoded values, no implicit transform):
        scheme, auth, host, port, path, query, fragment

    Mutable fields — urllib.parse-style (encode/decode transparently):
        hostname   unicode ↔ IDNA/punycode; delegates storage to ``host``
        username   decoded plain-text; encodes on write, updates ``auth``
        password   decoded plain-text; encodes on write, updates ``auth``

    Read-only computed fields (present in both conventions):
        netloc, request_uri, url, host_ip, is_valid_dns

    Query-parameter dict views (all decode via ``unquote_plus``):
        query_params        dict[str, str|None]       last-value-wins; writable
        query_params_list   list[tuple[str, str|None]] ordered, lossless; writable
        query_params_multi  dict[str, list[str|None]]  all values per key; read-only

    Relationship between ``host`` and ``hostname``:
        These differ only when read.  ``host`` is the storage/wire-format
        field: always ASCII/ACE, suitable for direct URL embedding.
        ``hostname`` is the presentation-layer counterpart, decoded to unicode.
        Assigning to either accepts unicode or ASCII, and performs any IDNA
        encoding via the module-level hooks (IDNA2003 by default; see
        configure_idna()).  Setting either to ``"münchen.de"`` stores
        ``"xn--mnchen-3ya.de"``, which is what ``host`` then returns, while
        ``hostname`` returns ``"münchen.de"``.
        A non-ASCII name which cannot be encoded raises ValueError, whether
        assigned or in a URL being parsed; a failed assignment leaves the URL
        unchanged.  ASCII names are stored as given, without validation, since
        not every URI names a DNS host; see ``is_valid_dns`` to check.
        Assigning a bare IPv6 address to either adds the brackets which a URL
        requires: ``"::1"`` is stored, and read back, as ``"[::1]"``.

    String forms:
        ``str(u)`` is the stored form, with an ASCII host, for use by software.
        ``u.ustr()`` is a Unicode form, for display to people.  Format specs offer both:
        ``f'{u}'`` for the first, and ``f'{u:u}'`` or, with only the host in
        Unicode, ``f'{u:uh}'`` for the second.  Add ``-a`` to any of these to
        redact ``auth``, as in ``f'{u:-a}'``, or ``-p`` for only the password.

    Redacting query parameters:
        Wherever ``auth`` or the password is redacted, which includes every
        ``repr()``, so are the values of the query parameters which you name.
        None are by default, since we can't know which are secret.  Name them
        for all objects of a subclass with ``REDACT_QUERY_PARAMS``, or for one
        object with ``add_redacted_query_params()``.  ``str()`` never redacts.

    Relationship between ``auth``, ``username``, and ``password``:
        ``auth`` holds the raw percent-encoded userinfo string
        (e.g. ``"user%40corp:s3cr%3At"``).  Assign to it directly when you
        already have a correctly encoded string.  ``username`` and ``password``
        accept plain unicode, encode it for you, and splice only their half
        into ``auth`` without touching or re-encoding the other half.
    """

    REDACT_QUERY_PARAMS: typing.ClassVar[AbstractSet[str]] = frozenset()
    """Names of query parameters to redact, for subclasses to override.

    This replaces the parent's; to extend that, use ``Parent.REDACT_QUERY_PARAMS | {...}``.
    """

    # Those added to this object.  Immutable, so that copies do not share changes,
    # and defaulted here since not every object is made by way of __init__.
    _added_redactions: frozenset[str] = frozenset()

    # str's own format spec, then our type, then what to redact.
    _FORMAT_SPEC = re.compile(r'(.*?)(uh?)?(?:-([ap]))?', re.DOTALL)

    _FIELDS = ('scheme', 'auth', 'host', 'port', 'path', 'query', 'fragment')

    def __init__(self, u: str = ''):
        self._u = _parse_url(u)

    def __init_subclass__(cls, **kwargs: typing.Any) -> None:
        super().__init_subclass__(**kwargs)
        _query_param_names(cls.REDACT_QUERY_PARAMS)     # find mistakes early

    @classmethod
    def from_parts(
        cls,
        *,
        scheme: str | None = None,
        host: str | None = None,
        hostname: str | None = None,
        port: int | None = None,
        auth: str | None = None,
        username: str | None = None,
        password: str | None = None,
        path: str | None = None,
        query: str | None = None,
        query_params: 'QueryParamDictInput | None' = None,
        query_params_list: 'QueryParamListInput | None' = None,
        fragment: str | None = None,
    ) -> 'MutableURL':
        """Construct a MutableURL directly from its component parts.

        All parameters are keyword-only.  Omitted parameters default to None
        (absent from the resulting URL).  Three groups of parameters are
        mutually exclusive — passing more than one from any group raises
        ValueError:

            host / hostname
                Two names for the same thing here, exactly as when assigning
                to those properties: ASCII is stored as-is, unicode is
                IDNA-encoded via the module-level hook (see configure_idna()),
                and a bare IPv6 address gains brackets.

            auth / (username, password)
                ``auth`` accepts a raw percent-encoded userinfo string such as
                ``"user%40corp:s3cr%3At"`` (stored as-is).
                ``username`` and ``password`` accept plain-text strings and
                percent-encode them before storage; either may be omitted
                independently.  Supplying only ``password`` (with no
                ``username``) produces a ``:token`` userinfo, which is the
                conventional form for bearer-token credentials in REST APIs.

            query / query_params / query_params_list
                ``query`` accepts a raw query string (no leading ``?``).
                ``query_params`` accepts a ``dict[str, str | None]``; key
                order follows dict iteration order.
                ``query_params_list`` accepts a
                ``list[tuple[str, str | None]]`` for precise ordering or
                multi-value keys.
                All three encode via ``quote_plus``, matching the
                ``query_params*`` property behaviour.  An empty dict or list
                produces no query string (same as omitting the parameter).
        """
        # -- mutual exclusion -------------------------------------------------
        if host is not None and hostname is not None:
            raise ValueError("host and hostname are mutually exclusive")
        if auth is not None and (username is not None or password is not None):
            raise ValueError("auth and username/password are mutually exclusive")
        n_query = sum(x is not None for x in (query, query_params, query_params_list))
        if n_query > 1:
            raise ValueError(
                "query, query_params, and query_params_list are mutually exclusive"
            )

        # -- resolve host -----------------------------------------------------
        resolved_host = host if hostname is None else hostname

        # -- resolve auth -----------------------------------------------------
        resolved_auth = auth
        if username is not None or password is not None:
            raw_user = (
                _encode_userinfo(username, is_password=False)
                if username is not None
                else ''
            )
            if password is not None:
                resolved_auth = f'{raw_user}:{_encode_userinfo(password, is_password=True)}'
            else:
                resolved_auth = raw_user or None

        # -- resolve query ----------------------------------------------------
        resolved_query = query
        if query_params is not None:
            resolved_query = _encode_query_params(list(query_params.items()))
        elif query_params_list is not None:
            resolved_query = _encode_query_params(query_params_list)

        obj = cls.__new__(cls)
        obj._u = _URL(
            scheme=scheme,
            auth=resolved_auth,
            host=resolved_host,
            port=port,
            path=path,
            query=resolved_query,
            fragment=fragment,
        )
        return obj

    # -- internal helpers ----------------------------------------------------

    def _setter_for(self, new_field):
        """Return a setter that rebuilds _u with one field replaced.

        Field values are read from self._u at *call* time (not at the time
        _setter_for is invoked) so that interleaved mutations compose
        correctly.
        """
        other_fields = [f for f in type(self)._FIELDS if f != new_field]

        def _f(s, new_value):
            params = {f: getattr(s._u, f) for f in other_fields}
            params[new_field] = new_value
            s._u = _URL(**params)

        return _f

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, MutableURL):
            return NotImplemented
        return (self._u.scheme, self._u.auth, self._u.host, self._u.port,
                self._u.path, self._u.query, self._u.fragment) == (
                other._u.scheme, other._u.auth, other._u.host, other._u.port,
                other._u.path, other._u.query, other._u.fragment)

    def __str__(self) -> str:
        return str(self._u)

    def ustr(
        self,
        *,
        host_only: bool = False,
        redact_auth: bool = False,
        redact_password: bool = False,
    ) -> str:
        """The URL in Unicode, for display to people in their own language.

        The hostname is decoded as for ``hostname``, and percent-encoded UTF-8
        is decoded in the path, query and fragment.  With ``host_only``, only
        the hostname is decoded:

        >>> u = MutableURL('https://xn--bcher-kva.example/caf%C3%A9?q=a%26b')
        >>> u.ustr()
        'https://bücher.example/café?q=a%26b'
        >>> u.ustr(host_only=True)
        'https://bücher.example/caf%C3%A9?q=a%26b'

        These stay encoded, or become so:

        - ASCII, such as ``%2F`` or ``%20``, which might change the meaning
        - bytes which are not UTF-8
        - whitespace, and control, text-direction and invisible characters
        - a username or password, which could otherwise resemble a hostname
        - a hostname which can't be decoded, or which has characters that could
          be mistaken for URL syntax

        ``redact_auth`` shows ``***`` in place of any username and password.
        ``redact_password`` keeps the username, so is only suitable if that is
        not itself a secret: access tokens are often sent as the username.
        Prefer ``redact_auth`` for logs; it wins if both are given.

        >>> u = MutableURL('https://phil:s3cret@example.com/')
        >>> u.ustr(redact_auth=True)
        'https://***@example.com/'
        >>> u.ustr(redact_password=True)
        'https://phil:***@example.com/'

        Either one also redacts the query parameters which have been named as
        secret; see ``add_redacted_query_params()``.  Nothing else is redacted:
        secrets in other query parameters, the path or the fragment are shown.

        This is only for display.  Use ``str()`` for anything which will parse
        the URL, and for security decisions: different hostnames can look the
        same in Unicode.
        """
        u = self._u
        if redact_auth or redact_password:
            u = self._redacted(password_only=not redact_auth)
        return u.ustr(host_only=host_only)

    def __format__(self, format_spec: str) -> str:
        """Format as for ``str``, with two more types to select ``ustr()``.

        ``u`` is ``ustr()`` and ``uh`` is ``ustr(host_only=True)``.  As with other
        types they go last, so may follow a width: ``f'{url:>60u}'``.

        After that, with or without a type, ``-a`` is "minus auth" and ``-p`` is
        "minus password", as for the ``redact_auth`` and ``redact_password``
        parameters of ``ustr()``: ``f'{url:u-a}'``, or ``f'{url:-a}'`` to redact
        the ``str()`` form.
        """
        match = self._FORMAT_SPEC.fullmatch(format_spec)
        assert match is not None        # every part is optional
        str_spec, unicode_type, redact = match.groups()
        if unicode_type:
            text = self.ustr(
                host_only=unicode_type == 'uh',
                redact_auth=redact == 'a',
                redact_password=redact == 'p',
            )
        elif redact:
            text = str(self._redacted(password_only=redact == 'p'))
        else:
            text = str(self)
        if unicode_type and str_spec.endswith('s'):     # there can be only one type
            raise ValueError(f'Invalid format specifier {format_spec!r} for MutableURL')
        return format(text, str_spec)

    def __repr__(self) -> str:
        """For debugging.  Always redacted, as for ``f'{url:-a}'``.

        Use ``str()`` for the exact URL.
        """
        return f"MutableURL('{self._redacted()}')"

    def add_redacted_query_params(self, *names: str) -> None:
        """Name query parameters of this object whose values are secret.

        They are then redacted by ``repr()``, and wherever ``auth`` or the
        password is.  This only affects how the URL is shown: the URL itself, and
        so ``str()`` and ``==``, do not change.

        >>> u = MutableURL('https://api.example/v1?token=abc&page=2')
        >>> u.add_redacted_query_params('token', 'sig')
        >>> f'{u:-a}'
        'https://api.example/v1?token=***&page=2'

        Names are as in ``query_params``, so not percent-encoded, but match
        whatever their case.  They need not be in the URL yet.  They add to any
        already named, here or by the class, and can't be removed.

        A copy of this object keeps the names, but a new object made from
        ``str(u)`` does not.  If you use the same names throughout your code, then
        it is safer to set ``REDACT_QUERY_PARAMS`` in a subclass.
        """
        self._added_redactions |= _query_param_names(frozenset(names))

    def _redacted(self, *, password_only: bool = False) -> _URL:
        """The URL with stars in place of everything which should be redacted."""
        names = _query_param_names(self.REDACT_QUERY_PARAMS) | self._added_redactions
        return self._u.redacted(password_only=password_only, query_names=names)

    # -- mutable base fields (urllib3-style) ----------------------------------

    scheme = property(lambda s: s._u.scheme,
                      lambda s, v: s._setter_for('scheme')(s, v),
                      doc="The scheme, such as ``https``, or None.")
    auth   = property(lambda s: s._u.auth,
                      lambda s, v: s._setter_for('auth')(s, v),
                      doc="The raw percent-encoded ``username:password``, or None.")
    host   = property(lambda s: s._u.host,
                      lambda s, v: s._setter_for('host')(s, v),
                      doc="The host in ASCII, or None; IDNA-encodes any Unicode you assign.")
    port   = property(lambda s: s._u.port,
                      lambda s, v: s._setter_for('port')(s, v),
                      doc="The port as an int, or None if the URL does not give one.")
    path   = property(lambda s: s._u.path,
                      lambda s, v: s._setter_for('path')(s, v),
                      doc="The raw path, with any percent-encoding, or None.")
    query  = property(lambda s: s._u.query,
                      lambda s, v: s._setter_for('query')(s, v),
                      doc="The raw query string, without the ``?``, or None.")
    fragment = property(lambda s: s._u.fragment,
                        lambda s, v: s._setter_for('fragment')(s, v),
                        doc="The raw fragment, without the ``#``, or None.")

    # -- mutable derived fields (urllib.parse-style) --------------------------

    def _get_hostname(self) -> str | None:
        """Unicode (IDNA-decoded) hostname; passes through IP literals unchanged.

        Decodes via the module-level decode hook; see configure_idna().
        """
        return _decode_host(self._u.host)

    def _set_hostname(self, value: str | None) -> None:
        """Set hostname from a unicode or ACE string; IDNA-encodes before storage.

        Encodes via the module-level encode hook; see configure_idna().
        Raises ValueError if the hostname cannot be encoded.
        Assigning None clears the host entirely.
        """
        self.host = value

    hostname = property(_get_hostname, _set_hostname)

    @property
    def host_ip(self) -> str | None:
        """The IP address in ``host``, without IPv6 brackets, or None if not an IP.

        This is not a DNS lookup; it detects whether the host field in the URL
        is an IP address as given.

        The address is not normalized: one address can be written in several
        ways, so normalize before comparing it or using it as a lookup key, for
        example with ``str(ipaddress.ip_address(u.host_ip))``.

        None does not mean that the host is safe to connect to: a name can
        resolve to any address, and some resolvers accept shorthand such as
        ``127.1``.
        """
        host = self._u.host
        if not host or not _is_ip_literal(host):
            return None
        if not host.startswith('['):
            return host
        # Brackets alone do not make it an IPv6 address.
        raw = host[1:-1]
        return raw if _bracket_raw_ipv6(raw) == host else None

    @property
    def is_valid_dns(self) -> bool:
        """Whether ``host`` is well-formed as a DNS name.

        This checks syntax only: nothing is looked up.  It is False if there is
        no host, if the host is an IP address (see ``host_ip``) or ends in an
        all-digit label as those do, if a label is empty, longer than 63
        characters, or starts or ends with a hyphen, if the name is longer than
        253 characters, or if it has anything other than letters, digits,
        hyphens and underscores.

        Underscores are not allowed in strict hostnames, but DNS has them in
        names such as ``_dmarc.example.com``.  One trailing dot is allowed.
        """
        host = self._u.host
        return host is not None and _is_dns_name(host)

    def _get_username(self) -> str | None:
        """Percent-decoded username, or None if no userinfo is present."""
        if self._u.auth is None:
            return None
        raw = self._u.auth.split(':', 1)[0]
        return _decode_userinfo(raw) if raw else None

    def _set_username(self, value: str | None) -> None:
        """Set the username from a plain-text (unicode) string.

        Percent-encodes the new value.  Preserves the existing raw-encoded
        password verbatim so it is never double-encoded.  Passing None removes
        the username while retaining any existing password.
        """
        # Preserve the raw-encoded password without touching it.
        raw_pass: str | None = None
        if self._u.auth and ':' in self._u.auth:
            raw_pass = self._u.auth.split(':', 1)[1]

        if value is None:
            self.auth = (f':{raw_pass}' if raw_pass is not None else None)
        else:
            encoded = _encode_userinfo(value, is_password=False)
            self.auth = (f'{encoded}:{raw_pass}'
                         if raw_pass is not None
                         else encoded)

    username = property(_get_username, _set_username)

    def _get_password(self) -> str | None:
        """Percent-decoded password, or None if not present."""
        if self._u.auth is None or ':' not in self._u.auth:
            return None
        raw = self._u.auth.split(':', 1)[1]
        return _decode_userinfo(raw) if raw else None

    def _set_password(self, value: str | None) -> None:
        """Set the password from a plain-text (unicode) string.

        Percent-encodes the new value.  Preserves the existing raw-encoded
        username verbatim so it is never double-encoded.  Passing None removes
        the password while retaining any existing username.
        """
        # Preserve the raw-encoded username without touching it.
        raw_user: str = ''
        if self._u.auth:
            raw_user = self._u.auth.split(':', 1)[0]

        if value is None:
            # Drop the password; clear auth entirely if username is also absent.
            self.auth = raw_user or None
        else:
            encoded = _encode_userinfo(value, is_password=True)
            self.auth = f'{raw_user}:{encoded}'

    password = property(_get_password, _set_password)

    # -- query-parameter dict views -------------------------------------------

    def _get_query_params(self) -> QueryParamDict:
        """Query parameters as a ``dict``; for repeated keys the **last** value wins.

        Keys and string values are percent-decoded (``+`` treated as space via
        ``unquote_plus``).  A parameter without an ``=`` sign (e.g. ``flag``
        in ``?flag&x=1``) maps to ``None``; a parameter whose value is the
        empty string (e.g. ``x`` in ``?x=``) maps to ``""`` — the two cases
        are distinct.

        Repeated-key policy: last-value-wins mirrors Python ``dict`` construction
        semantics and is the safest choice when callers know keys are unique.
        Use :attr:`query_params_multi` when you need all values.

        Setting this property replaces the **entire** query string.  Key order
        follows iteration order of the source dict (insertion-ordered in Python
        3.7+).  To control key order precisely or preserve multi-values, set
        :attr:`query_params_list` instead.
        """
        return _QueryParamView(self._set_query_params, dict(_parse_query_params(self._u.query)))

    def _set_query_params(self, params: QueryParamDictInput) -> None:
        self.query = _encode_query_params(list(params.items()))

    query_params = property(_get_query_params, _set_query_params)

    def _get_query_params_list(self) -> QueryParamList:
        """Query parameters as an ordered list of ``(key, value)`` pairs.

        This is the lossless representation: every parameter appears in its
        original position, repeated keys are preserved, and the ``None`` /
        ``""`` distinction for valueless parameters is maintained.  Keys and
        string values are percent-decoded (``+`` treated as space).

        Setting this property replaces the **entire** query string from the
        supplied list.  ``None`` values serialise without an ``=`` sign;
        ``""`` values serialise as ``key=``.
        """
        return _parse_query_params(self._u.query)

    def _set_query_params_list(self, params: QueryParamListInput) -> None:
        self.query = _encode_query_params(params)

    query_params_list = property(_get_query_params_list, _set_query_params_list)

    @property
    def query_params_multi(self) -> QueryParamMulti:
        """Query parameters as a ``dict`` mapping each key to a list of all its values.

        All occurrences of a repeated key are collected into a list in the
        order they appear in the query string.  The ``None`` / ``""``
        distinction is preserved within each list.  Keys and string values are
        percent-decoded (``+`` treated as space).

        This property is **read-only**.  To set multi-value parameters, assign
        to :attr:`query_params_list` with the desired ``(key, value)`` pairs.

        Example::

            url = MutableURL("https://example.com/search?color=red&color=blue&lang=en")
            url.query_params_multi
            # {"color": ["red", "blue"], "lang": ["en"]}
        """
        result: QueryParamMulti = {}
        for k, v in _parse_query_params(self._u.query):
            result.setdefault(k, []).append(v)
        return result

    # -- read-only computed fields (both conventions) -------------------------

    @property
    def netloc(self) -> str | None:
        """The authority component, ``[userinfo@]host[:port]`` (RFC 3986 section 3.2).

        Named ``netloc`` to match urllib.parse; the name comes from RFC 1808.
        Unlike urllib3's ``netloc``, this includes any userinfo, so it can
        contain credentials.
        """
        return self._u.netloc

    @property
    def request_uri(self) -> str:
        """The path and query, as sent in an HTTP request line.

        This is the origin-form of the request target (RFC 9112 section 3.2.1).
        An empty path becomes ``/``, and the fragment is never included.
        Named ``request_uri`` to match urllib3; the name comes from RFC 2616.
        """
        return self._u.request_uri

    @property
    def url(self) -> str:
        """The entire URL, unredacted; the same as ``str(self)``.

        This includes any credentials.  For logs, use ``ustr(redact_auth=True)``
        or the ``-a`` format spec instead.
        """
        return self._u.url


# vim: set sw=4 et :
# EOF
