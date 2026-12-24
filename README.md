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

### Installation

Add as a dependency to your project; you might want the `idna` extra too
(see below); for example, using `uv` and `pyproject.toml` you might run:

```sh
uv add 'mutable-url[idna]'
```

### Basic Usage

To use:

<!-- invisible-code-block: python
# sybil test setup
def call_func_wanting_url(urlstr: str) -> None:
    assert isinstance(urlstr, str)
-->

```python
from mutable_url import MutableURL

u = MutableURL('http://www.example.org/hum')
u.scheme = 'https'

print(u)
assert str(u) == 'https://www.example.org/hum'
call_func_wanting_url(u.url)

u2 = MutableURL.from_parts(scheme='https', host='www.example.com',
                           query_params={'foo': 'bar', 'baz': '3'})
print(u2)
assert str(u2) == 'https://www.example.com?foo=bar&baz=3'
```

The `from_parts` class-method constructor requires keyword invocation.  You
can start with an empty URL.  There is no default scheme.  At present, the
query_params values must be strings.

A `MutableURL` can be reconstructed into a string form via `str()` or by using
the `.url` property (which just does that for you). This is the most stable
interface for passing into other URL handling classes: I haven't found any
other intermediate representation for cross-API compatibility worth the added
complexity.

The Authority section is supported, including further virtualized accessors to
allow individual access to `username` and `password` fields.  Either one can
be empty, to support auth schemes which only use one or the other (such as
issued tokens provided as a password for an empty user).

The hostname part has two forms, which differ only when IDNA
internationalisation is in play:
 * `host`: the on-the-wire ASCII form (ACE), which is also what appears in the URL
 * `hostname`: the presentation-layer form, as UTF-8

There are multiple accessors for query parameters handling:
 * `query_params`: a simple `dict` view which assumes keys are not repeated
 * `query_params_multi`: a dict where the value is a list of strings, one for
   each instance
 * `query_params_list`: a list of `(key,value)` tuples.

Fragments are supported.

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

You simply inject the IDNA handler you want.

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
is not valid in IDNA2008 will raise `idna.IDNAError`.

Under IDNA2003, both `u.host` and `u.hostname` become `strasse.example`.
Under IDNA2008, `u.host` becomes `xn--strae-oqa.example` while `u.hostname` is `straße.example`.

Modern browsers all use IDNA2008, so if you are working with internationalized
hostnames at all, then you probably do want to inject the handling.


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
