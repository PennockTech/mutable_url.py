mutable_url.py
==============

[![PyPI version](https://img.shields.io/pypi/v/mutable-url)](https://pypi.org/project/mutable-url/)

This repository holds the source for the `mutable_url` Python package.  
It is available from PyPI as `mutable-url`.

This package provides one utility class, `MutableURL`.

It also has one hook-point, `configure_idna`, to allow callers to opt into
using correct modern DNS internationalised hostnames; the default is to use
only the IDNA support in Python stdlib, which is out of date _but_ usually
good enough.

As well as making URL objects mutable, `MutableURL` includes handling for
Unicode and for redacting sensitive fields.


## Installation

Add as a dependency to your project; you might want the `idna` extra too
(see below); for example, using `uv` and `pyproject.toml` you might run:

```sh
uv add 'mutable-url[idna]'
```


## Basic Usage

To use:

<!-- invisible-code-block: python
# sybil test setup
def call_func_wanting_url(urlstr: str) -> None:
    assert isinstance(urlstr, str)
def call_func_wanting_ftp_url(urlstr: str) -> None:
    assert isinstance(urlstr, str) and urlstr.startswith('ftp:')
-->

```python
from mutable_url import MutableURL

u = MutableURL('http://www.example.org/hum')
u.scheme = 'https'

print(u)
assert str(u) == 'https://www.example.org/hum'
call_func_wanting_url(u.url)
u.scheme = 'ftp'
call_func_wanting_ftp_url(u.url)

u2 = MutableURL.from_parts(scheme='https', host='www.example.com',
                           query_params={'foo': 'bar', 'baz': '3'})
print(u2)
assert str(u2) == 'https://www.example.com?foo=bar&baz=3'
```

The `from_parts` class-method constructor requires keyword invocation.  You
can start with an empty URL, `MutableURL()`.  There is no default scheme.  At
present, the query_params values must be strings.

A `MutableURL` can be reconstructed into a string form via `str()` or by using
the `.url` property (which just does that for you). This is the most stable
interface for passing into other URL handling classes: I haven't found any
other intermediate representation for cross-API compatibility worth the added
complexity.

The Authority section is supported, including further virtualized accessors to
allow individual access to `username` and `password` fields.  Either one can
be empty, to support auth schemes which only use one or the other (such as
issued tokens provided as a password for an empty user).  They are redacted in
`repr()`, but shown in `str()` and `.url`; there are redaction options,
described below.

Hostnames (`host` and `hostname`) will be discussed below.

If the host is an IP address, then `host_ip` is that address as a string,
without the square brackets which URLs put around IPv6; otherwise it is `None`.

There are multiple accessors for query parameters handling:
 * `query_params`: a simple `dict` view which assumes keys are not repeated
 * `query_params_multi`: a dict where the value is a list of strings, one for
   each instance
 * `query_params_list`: a list of `(key,value)` tuples.

Fragments are supported.


## Unicode and Internationalisation

### Hostnames

The hostname part has two forms, which differ only when IDNA
internationalisation is in play:
 * `host`: the on-the-wire ASCII form (ACE), which is also what appears in the URL
 * `hostname`: the presentation-layer form, as Unicode

They differ only when read.  You can assign Unicode or ASCII to either one, and
Unicode is encoded for you.  If it can't be encoded then you get a `ValueError`,
as you do when parsing a URL with such a host.

ASCII hosts are stored as given, because not every URI refers to a host in DNS.
Use `is_valid_dns` to check whether the host is well-formed as a DNS name.  It's
false for an IP address, or when there is no host.  Underscores are accepted.

```python
from mutable_url import MutableURL

assert MutableURL('https://_dmarc.example.com/').is_valid_dns
assert not MutableURL('https://a..b/').is_valid_dns
assert not MutableURL('https://192.0.2.1/').is_valid_dns
```

### Displaying URLs

To show a URL to people in their own language, use `.ustr()`, or the `u` type in
a format specification.  To decode only the hostname, use
`.ustr(host_only=True)` or `uh`.  Either type can follow the usual string
formatting, such as a width.

```python
from mutable_url import MutableURL

u = MutableURL('https://xn--bcher-kva.example/caf%C3%A9?q=a%26b')

assert f'{u}' == 'https://xn--bcher-kva.example/caf%C3%A9?q=a%26b'
assert f'{u:u}' == u.ustr() == 'https://bücher.example/café?q=a%26b'
assert f'{u:uh}' == u.ustr(host_only=True) == 'https://bücher.example/caf%C3%A9?q=a%26b'
assert f'{u:>40u}' == '     https://bücher.example/café?q=a%26b'
```

This is only for display; keep using `str()` to pass the URL to other software.
Anything which might change the meaning or mislead the reader stays encoded:
ASCII such as `%2F`, bytes which aren't UTF-8, whitespace, invisible characters,
any username or password, and hostnames with characters resembling URL syntax.

### IDNA

This is about correct handling of non-ASCII hostnames in URLs.

The `mutable_url` package carefully does not have any required dependencies.
But Python provides only IDNA2003 support in the standard library.
For full compliance with newer TLDs or strict conformance, it is necessary
to use IDNA2008 instead.

Support for this is provided via a hook to allow overriding the IDNA encoding
and decoding; it was designed to support the `idna` package, but should be
sufficient for any other encoding package and any future DNS updates to change
the codec needed.

The packaging provides an optional extra dependency of `idna`; using a
dependency specifier of `mutable-url[idna]` will install IDNA packages, using
whichever implementation of an IDNA library we think is currently good for
current DNS specifications.  This does NOT wire up the use of that dependency.
We do not automatically change behavior in subtle hard-to-debug ways based on
presence or absence of the package.

To use the full IDNA support, you simply inject the IDNA handler you want.

```python
import idna
import mutable_url
from mutable_url import MutableURL

mutable_url.configure_idna(
   encode=lambda h: idna.encode(h, uts46=True).decode('ascii'),
   decode=idna.decode,
)

u = MutableURL('https://straße.example/Haus42')
print(u, u.host, u.hostname, sep='\n')

assert str(u) == 'https://xn--strae-oqa.example/Haus42'
assert u.host == 'xn--strae-oqa.example'
assert u.hostname == 'straße.example'
```

The hooks are only called for hostnames which need converting, so they do not
need to handle IP addresses, plain ASCII hostnames, or URLs without a host.
Exceptions from a hook propagate to your code: with the above, a hostname which
is not valid in IDNA2008 will raise `idna.IDNAError` (which is a `ValueError`).
The exception is `.ustr()`, which shows the ASCII form of a hostname if the
`decode` hook raises a `ValueError`.
The `encode` hook has to return ASCII; returning anything else is a `ValueError`.

Under IDNA2003, both `u.host` and `u.hostname` become `strasse.example`.
Under IDNA2008, `u.host` becomes `xn--strae-oqa.example` while `u.hostname` is `straße.example`.

Modern browsers don't quite use either of these; they have a baseline of
[Unicode Technical Standard (UTS) #46](https://unicode.org/reports/tr46/).
UTS #46, speaking very loosely, follows IDNA2008 but accepts some extras, and
browsers then have their own rules beyond that.

The `idna` package provides UTS #46 mapping.
I'm not aware of libraries which track what each browser does and where they
might diverge.

If you work with internationalised hostnames at all, you probably do want
to inject a handler.  The example above is probably good enough for most
use-cases.
We're open to making changes if needed to better support different URL
profiles, such as browser-compatible handling.
We're not open to becoming responsible for staying up-to-date on browser
vagaries.


## Credential Redaction

To keep credentials out of what you show, pass `redact_auth=True` to `.ustr()`,
or put `-a` ("minus auth") at the end of the format specification.  That works
without `u` too, for the plain `str()` form.  To hide only the password, use
`redact_password=True` or `-p`.

```python
from mutable_url import MutableURL

u = MutableURL('https://phil:s3cret@xn--bcher-kva.example/')

assert f'{u:-a}' == 'https://***@xn--bcher-kva.example/'
assert f'{u:u-a}' == u.ustr(redact_auth=True) == 'https://***@bücher.example/'
assert f'{u:u-p}' == u.ustr(redact_password=True) == 'https://phil:***@bücher.example/'
```

Use `redact_auth` for logs, because access tokens are often sent as the username.

We can't know which query parameters are secret, so none are redacted unless you
name them.  The best way is with a subclass, which you then use everywhere:

```python
from mutable_url import MutableURL

class ApiURL(MutableURL):
    REDACT_QUERY_PARAMS = frozenset({'access_token', 'client_secret'})

u = ApiURL('https://phil:s3cret@api.example/v1?access_token=abc&page=2')

assert f'{u:-a}' == 'https://***@api.example/v1?access_token=***&page=2'
```

This replaces any names from the parent class.  To extend those instead, use
`REDACT_QUERY_PARAMS = ApiURL.REDACT_QUERY_PARAMS | {'sig'}`.

For ad-hoc use, you can add names to one object.  Those are redacted as well as
any from its class.

```python
u = MutableURL('https://api.example/v1?token=abc&page=2')
u.add_redacted_query_params('token', 'sig')

assert f'{u:-a}' == 'https://api.example/v1?token=***&page=2'
assert str(u) == 'https://api.example/v1?token=abc&page=2'
```

Copying the object keeps those names, but `MutableURL(str(u))` is a new object
without them, which is why we recommend the subclass.

Names match in any case, and are redacted whenever the username or password is,
so with `-p` too.  Secrets in the path or fragment are never redacted.

The `repr()` of a `MutableURL` is always redacted in the same way as `-a`, so
evaluating it might not give you back the same URL.
Errors from parsing a malformed URL don't quote the username or password either.
If you need more detail to debug one, then the original error from Python's
`urllib.parse` is in the `__context__` of the exception, and might quote them.

Only `repr(u)` and the options above redact.
`str(u)`, `u.url`, `repr(u.url)`, `f'{u}'` and logging with `%s` all show
the full URL, secrets included.
This is fundamental to "the string form is the full URL".

We offer facilities to help make safe handling possible, but our primary goal
is URL manipulation.  We will not seal "the real URL" away inside a box which
needs an incantation to open.


## Security

This is a URL manipulation library and does not make connections or establish
policy itself.  At heart, we're a text manipulation library.  But we're a text
manipulation library with a purpose, designed to make life easier for those
handling URLs.

Any time a hostname is transformed (IDNA) it can change identity in a manner
which can interact poorly with hostname-based access control checks.  Think
carefully about what you display and what you check.

In particular, `.ustr()` and `.hostname` are for people to read, not for making
security decisions.  Different hostnames can look the same in Unicode, such as
when a Cyrillic letter stands in for a Latin one, and we do not detect that.
Text in right-to-left scripts might also be displayed in a different order to
that of the URL.  Where it matters which site this is, show or check `str()` or
`.host`.

If you decide to resolve to IPs, use the `.host` attribute as the DNS or IP
address to map into a set of IP addresses, and ensure that this checked set
is also passed into the connection logic such that the same resolution is
used.

### Gotchas

Assigning Unicode's non-ASCII "full-width" digits in IP-address form to be a
hostname sounds iffy.  It is, and DNS specs don't like it, but browser specs
support it.  Users relying upon input methods may not have a better choice.
We do pass the input string into the IDNA layer and grab a resulting IP
address out as such.

Thus if you accept non-ASCII hostnames, to detect an IP address you need to
actually let `MutableURL` process the input, and then use `.host_ip`.

The `.host_ip` value is not normalized.  The same address can be written in
more than one way, so if you want to compare it or use it as a lookup key, then
normalize it first; for example, with Python's `ipaddress` module.

A `.host_ip` of `None` does not mean that the host is safe.  Any hostname might
resolve to an internal address, and some resolvers accept shorthand such as
`127.1`, which we do not treat as an IP address.  Check the resolved addresses.


## AI Disclosures

The original implementation of `MutableURL` was written by a human and
committed to a private repository on 2018-04-27.
That initial version depended upon `urllib3` (by way of `requests`).

On 2026-02-18, Anthropic's Claude was used to rewrite the implementation; the
code was subjected to thorough human code-review and there were many
iterations as aspects were refined.  The goal was to move to only depending
upon the Python stdlib, to add more accessors (for compatibility with API
expectations of _both_ `urllib` _and_ `urllib3`), and to add tests.  Along the
way, we also collected IDNA support, while keeping the default as stdlib-only.

Ongoing maintenance heavily uses AI tools (primarily Claude).
