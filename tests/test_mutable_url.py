# tests/test_mutable_url.py
"""Tests for mutable_url.MutableURL."""

# Run directly:   python tests/test_mutable_url.py
# Run via pytest: uv run pytest tests/test_mutable_url.py -v
#
# pytest does not natively detect the pyproject.toml, so will look for an
# installed copy of the library instead of the version in-repo, unless you
# invoke via 'uv' or equivalent tooling.

import copy
import importlib.metadata
import pickle
import traceback

import pytest

import mutable_url
from mutable_url import MutableURL

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reset_idna_hooks():
    """Restore module-level IDNA hooks to their stdlib defaults."""
    mutable_url.configure_idna(
        encode=mutable_url._default_encode_host,
        decode=mutable_url._default_decode_host,
    )


@pytest.fixture(autouse=True)
def reset_idna():
    """Guarantee each test starts and ends with the default IDNA hooks."""
    _reset_idna_hooks()
    yield
    _reset_idna_hooks()


# ---------------------------------------------------------------------------
# Parsing and round-trip fidelity
# ---------------------------------------------------------------------------

class TestParsing:

    @pytest.mark.parametrize("url, field, expected", [
        ("https://example.com/path",            "scheme",   "https"),
        ("https://example.com/path",            "host",     "example.com"),
        ("https://example.com:8080/path",       "port",     8080),
        ("https://example.com/path?q=1",        "query",    "q=1"),
        ("https://example.com/path#sec",        "fragment", "sec"),
        ("https://example.com/a/b/c",           "path",     "/a/b/c"),
        ("https://user:pass@example.com/",      "auth",     "user:pass"),
        ("https://user@example.com/",           "auth",     "user"),
        # absent components come back as None
        ("https://example.com/",                "query",    None),
        ("https://example.com/",                "fragment", None),
        ("https://example.com/",                "auth",     None),
        ("https://example.com/",                "port",     None),
    ])
    def test_field(self, url, field, expected):
        assert getattr(MutableURL(url), field) == expected

    @pytest.mark.parametrize("url", [
        "https://example.com/",
        "https://example.com:8080/path?q=1#frag",
        "https://user:pass@example.com/",
        "http://example.com",
        "ftp://ftp.example.com/pub/file.tar.gz",
        "https://example.com/path%20with%20spaces",
    ])
    def test_roundtrip(self, url):
        """Parsing then stringifying should reproduce the original URL."""
        assert str(MutableURL(url)) == url


# ---------------------------------------------------------------------------
# Mutation of base fields
# ---------------------------------------------------------------------------

class TestMutation:

    @pytest.mark.parametrize("field, new_value, expected_url", [
        ("scheme",   "ftp",        "ftp://example.com/path"),
        ("host",     "other.com",  "https://other.com/path"),
        ("port",     9090,         "https://example.com:9090/path"),
        ("path",     "/new",       "https://example.com/new"),
        ("query",    "x=2",        "https://example.com/path?x=2"),
        ("fragment", "top",        "https://example.com/path#top"),
    ])
    def test_set_base_field(self, field, new_value, expected_url):
        u = MutableURL("https://example.com/path")
        setattr(u, field, new_value)
        assert str(u) == expected_url

    def test_mutations_compose(self):
        """Sequential mutations should each take effect independently."""
        u = MutableURL("https://example.com/")
        u.scheme = "http"
        u.host = "other.org"
        u.port = 8080
        u.path = "/api"
        u.query = "v=1"
        u.fragment = "anchor"
        assert str(u) == "http://other.org:8080/api?v=1#anchor"

    def test_set_field_to_none_removes_it(self):
        u = MutableURL("https://example.com/path?q=1#frag")
        u.query = None
        u.fragment = None
        assert str(u) == "https://example.com/path"


# ---------------------------------------------------------------------------
# netloc and request_uri
# ---------------------------------------------------------------------------

class TestComputedFields:

    @pytest.mark.parametrize("url, expected_netloc", [
        ("https://example.com/",            "example.com"),
        ("https://example.com:8080/",       "example.com:8080"),
        ("https://user:pass@example.com/",  "user:pass@example.com"),
        ("https://user@example.com:9000/",  "user@example.com:9000"),
    ])
    def test_netloc(self, url, expected_netloc):
        assert MutableURL(url).netloc == expected_netloc

    @pytest.mark.parametrize("url, expected_uri", [
        ("https://example.com/",            "/"),
        ("https://example.com/path",        "/path"),
        ("https://example.com/path?q=1",    "/path?q=1"),
        # no path but query — edge case
        # https://example.com?q=1 has no path component; HTTP requires '/'
        # so request_uri correctly becomes '/?q=1', not '?q=1'
        ("https://example.com?q=1",         "/?q=1"),

    ])
    def test_request_uri(self, url, expected_uri):
        assert MutableURL(url).request_uri == expected_uri


# ---------------------------------------------------------------------------
# username / password  — encoding and independence
# ---------------------------------------------------------------------------

class TestUserinfo:

    @pytest.mark.parametrize("url, expected_user, expected_pass", [
        ("https://user:pass@example.com/",            "user",     "pass"),
        ("https://user@example.com/",                 "user",     None),
        ("https://example.com/",                      None,       None),
        # percent-encoded credentials are decoded for the caller
        ("https://user%40corp:s3cr%3At@example.com/", "user@corp", "s3cr:t"),
    ])
    def test_get_username_password(self, url, expected_user, expected_pass):
        u = MutableURL(url)
        assert u.username == expected_user
        assert u.password == expected_pass

    @pytest.mark.parametrize("plain_user, expected_encoded", [
        ("alice",      "alice"),
        ("user@corp",  "user%40corp"),   # @ must be encoded in username
        ("u:name",     "u%3Aname"),      # : must be encoded in username
        ("héllo",      "h%C3%A9llo"),    # non-ASCII percent-encoded
    ])
    def test_set_username_encoding(self, plain_user, expected_encoded):
        u = MutableURL("https://example.com/")
        u.username = plain_user
        assert u.auth == expected_encoded

    @pytest.mark.parametrize("plain_pass, expected_encoded", [
        ("secret",      "secret"),
        ("p@ss",        "p%40ss"),       # @ must be encoded in password
        ("s3cr:t",      "s3cr:t"),       # : is allowed unencoded in password
        ("pàss",        "p%C3%A0ss"),    # non-ASCII percent-encoded
    ])
    def test_set_password_encoding(self, plain_pass, expected_encoded):
        u = MutableURL("https://user@example.com/")
        u.password = plain_pass
        assert u.auth == f"user:{expected_encoded}"

    def test_set_username_preserves_raw_password(self):
        """Changing username must not decode-and-re-encode the existing password."""
        # password contains a literal colon encoded as %3A
        u = MutableURL("https://old:s3cr%3At@example.com/")
        u.username = "new"
        # raw password must be exactly as parsed, not double-encoded
        assert u.auth == "new:s3cr%3At"

    def test_set_password_preserves_raw_username(self):
        """Changing password must not decode-and-re-encode the existing username."""
        u = MutableURL("https://user%40corp:old@example.com/")
        u.password = "newpass"
        assert u.auth == "user%40corp:newpass"

    def test_set_username_none_removes_user(self):
        u = MutableURL("https://user:pass@example.com/")
        u.username = None
        assert u.username is None
        assert u.password == "pass"
        assert u.auth == ":pass"

    def test_set_password_none_removes_password(self):
        u = MutableURL("https://user:pass@example.com/")
        u.password = None
        assert u.password is None
        assert u.username == "user"
        assert u.auth == "user"

    def test_set_both_none_clears_auth(self):
        u = MutableURL("https://user:pass@example.com/")
        u.password = None
        u.username = None
        assert u.auth is None
        assert "https://example.com/" == str(u)

    def test_credentials_survive_roundtrip_in_url(self):
        """Encoded credentials must appear verbatim in the reconstructed URL."""
        original = "https://user%40corp:s3cr%3At@example.com/"
        assert str(MutableURL(original)) == original


# ---------------------------------------------------------------------------
# hostname — IDNA / punycode with stdlib (IDNA2003)
# ---------------------------------------------------------------------------

class TestHostnameIDNA2003:
    """Tests using the default stdlib IDNA2003 hooks."""

    @pytest.mark.parametrize("unicode_host, expected_ace", [
        ("münchen.de",  "xn--mnchen-3ya.de"),
        ("例え.jp",     "xn--r8jz45g.jp"),
        ("ドメイン.テスト",  "xn--eckwd4c7c.xn--zckzah"),  # two non-ASCII labels
        ("example.com", "example.com"),  # pure ASCII — no change
    ])
    def test_set_hostname_encodes_to_ace(self, unicode_host, expected_ace):
        u = MutableURL("https://example.com/")
        u.hostname = unicode_host
        assert u.host == expected_ace

    @pytest.mark.parametrize("ace_host, expected_unicode", [
        ("xn--mnchen-3ya.de",                       "münchen.de"),
        ("xn--r8jz45g.jp",                          "例え.jp"),
        ("xn--eckwd4c7c.xn--zckzah",                "ドメイン.テスト"),
        ("example.com",                             "example.com"),
    ])
    def test_get_hostname_decodes_to_unicode(self, ace_host, expected_unicode):
        u = MutableURL(f"https://{ace_host}/")
        assert u.hostname == expected_unicode

    @pytest.mark.parametrize("ip_literal", [
        "192.168.1.1",
        "[::1]",
        "[2001:db8::1]",
    ])
    def test_ip_literals_pass_through_unchanged(self, ip_literal):
        u = MutableURL(f"https://{ip_literal}/")
        assert u.host == ip_literal
        assert u.hostname == ip_literal

    @pytest.mark.parametrize("field", ["host", "hostname"])
    @pytest.mark.parametrize("raw, stored", [
        ("::1",               "[::1]"),
        ("2001:db8::1",       "[2001:db8::1]"),
        ("::ffff:192.0.2.1",  "[::ffff:192.0.2.1]"),
        ("fe80::1%eth0",      "[fe80::1%eth0]"),
        # already bracketed: must not be wrapped twice
        ("[::1]",             "[::1]"),
    ])
    def test_raw_ipv6_is_bracketed_on_assignment(self, field, raw, stored):
        assigned = MutableURL("https://placeholder.example:8080/x")
        setattr(assigned, field, raw)
        built = MutableURL.from_parts(scheme="https", port=8080, path="/x", **{field: raw})

        for u in (assigned, built):
            assert u.host == stored
            assert u.hostname == stored
            assert str(u) == f"https://{stored}:8080/x"
            assert MutableURL(str(u)) == u

    @pytest.mark.parametrize("field", ["host", "hostname"])
    @pytest.mark.parametrize("not_ipv6", ["example.com:80", "192.0.2.1:80", "::g", "a:b"])
    def test_only_valid_ipv6_is_bracketed(self, field, not_ipv6):
        u = MutableURL("https://placeholder.example/")
        setattr(u, field, not_ipv6)
        assert u.host == not_ipv6

    @pytest.mark.parametrize("wide_host", [
        "\uff11\uff19\uff12.0.2.1",                            # fullwidth 192
        "\uff11\uff19\uff12.\uff10.\uff12.\uff11",             # all fullwidth
    ])
    def test_non_ascii_digits_are_not_an_ip_literal(self, wide_host):
        """Only ASCII digits make an IPv4 literal; others are for the codec to map."""
        assert not mutable_url._is_ip_literal(wide_host)
        assert MutableURL(f"https://{wide_host}/").host == "192.0.2.1"

        u = MutableURL("https://placeholder.example/")
        u.hostname = wide_host
        assert u.host == "192.0.2.1"

    def test_absurdly_long_numeric_label_is_not_an_ip_literal(self):
        """int() refuses very long digit strings; that must not reach the caller."""
        host = "1" * 5000 + ".0.2.1"
        assert MutableURL(f"https://{host}/").hostname == host

    def test_hostname_set_unicode_roundtrips(self):
        u = MutableURL("https://placeholder.com/path?q=1")
        u.hostname = "münchen.de"
        # host holds ACE, hostname decodes it back
        assert u.hostname == "münchen.de"
        assert u.host    == "xn--mnchen-3ya.de"
        assert str(u)    == "https://xn--mnchen-3ya.de/path?q=1"

    # --- IDNA2003 vs IDNA2008 behavioural difference ---
    #
    # 'faß.de' is the canonical example:
    #   IDNA2003 (stdlib): ß is case-folded to 'ss' → stored as 'fass.de'
    #   IDNA2008 (idna pkg): ß is a valid character → stored as 'xn--fa-hia.de'
    #
    def test_sharp_s_idna2003_folds_to_ss(self):
        u = MutableURL("https://example.com/")
        u.hostname = "faß.de"
        # stdlib IDNA2003 maps ß→ss; result is plain ASCII, no xn-- prefix
        assert u.host == "fass.de"

    @pytest.mark.parametrize("field", ["host", "hostname"])
    @pytest.mark.parametrize("name, stored", [
        ("straße",             "strasse"),
        ("münchen.de",         "xn--mnchen-3ya.de"),
        ("xn--mnchen-3ya.de",  "xn--mnchen-3ya.de"),
        ("foo%20bar",          "foo%20bar"),
        ("a..b",               "a..b"),       # invalid in DNS, but already ASCII
    ])
    def test_every_route_stores_the_same_host(self, field, name, stored):
        assigned = MutableURL("https://placeholder.example/p")
        setattr(assigned, field, name)
        built = MutableURL.from_parts(scheme="https", path="/p", **{field: name})
        parsed = MutableURL(f"https://{name}/p")

        for u in (assigned, built, parsed):
            assert u.host == stored
            assert str(u) == f"https://{stored}/p"

    @pytest.mark.parametrize("bad_host", [
        "a..ü",                # empty label
        "ü" * 64,              # label too long
        "ü." + "a" * 64,
        "[ü]",                 # brackets are for IP addresses
        "[::\uff11]",
        "example.com\uff0fp",  # fullwidth solidus, maps to "/"
        "\u2100.example",      # maps to "a/c.example"
    ])
    def test_unencodable_host_raises(self, bad_host):
        for field in ("host", "hostname"):
            u = MutableURL("https://example.com/p")
            with pytest.raises(ValueError):
                setattr(u, field, bad_host)
            assert str(u) == "https://example.com/p"
            with pytest.raises(ValueError):
                MutableURL.from_parts(**{field: bad_host})
        with pytest.raises(ValueError):
            MutableURL(f"https://{bad_host}/")

    def test_unencodable_host_error_names_the_host(self):
        with pytest.raises(ValueError, match=r"'a\.\.ü'"):
            MutableURL("https://a..ü/")

    def test_parse_unicode_host_encoded_at_parse_time(self):
        """A unicode host supplied in the URL string is encoded during parsing."""
        # urllib.parse.urlsplit does accept unicode input
        u = MutableURL("https://münchen.de/path")
        assert u.host     == "xn--mnchen-3ya.de"
        assert u.hostname == "münchen.de"


# ---------------------------------------------------------------------------
# host_ip
# ---------------------------------------------------------------------------

class TestHostIP:

    @pytest.mark.parametrize("url, expected", [
        ("https://192.0.2.1/",                "192.0.2.1"),
        ("https://user:pw@192.0.2.1:8080/",   "192.0.2.1"),
        ("https://[::1]/",                    "::1"),
        ("https://[2001:db8::1]:8080/",       "2001:db8::1"),
        ("https://[::ffff:192.0.2.1]/",       "::ffff:192.0.2.1"),
        ("https://[fe80::1%eth0]/",           "fe80::1%eth0"),
        # mapped to ASCII digits by the IDNA codec
        ("https://\uff11\uff19\uff12.0.2.1/", "192.0.2.1"),
    ])
    def test_ip_address(self, url, expected):
        assert MutableURL(url).host_ip == expected

    @pytest.mark.parametrize("url", [
        "https://example.com/",
        "https://münchen.de/",
        "https://192.0.2.1.example.com/",
        "https://192.0.2.256/",
        "https://[v1.a:b]/",            # RFC 3986 IPvFuture: bracketed, not IPv6
        # shorthand which some resolvers accept, but which is not an IP address
        "https://127.1/",
        "https://2130706433/",
        "https://0x7f.0.0.1/",
        "/just/path",
        "",
    ])
    def test_not_an_ip_address(self, url):
        assert MutableURL(url).host_ip is None

    @pytest.mark.parametrize("host, expected", [
        ("[2001:DB8:0:0::1]",  "2001:DB8:0:0::1"),
        ("010.0.0.1",          "010.0.0.1"),
    ])
    def test_not_normalized(self, host, expected):
        assert MutableURL.from_parts(host=host).host_ip == expected

    @pytest.mark.parametrize("host", ["[", "[]", "[::1", "[::g]", "[example.com]"])
    def test_malformed_brackets(self, host):
        assert MutableURL.from_parts(host=host).host_ip is None

    def test_follows_mutation(self):
        u = MutableURL("https://example.com/")
        u.hostname = "::1"
        assert u.host_ip == "::1"
        u.hostname = "example.com"
        assert u.host_ip is None

    def test_read_only(self):
        with pytest.raises(AttributeError):
            MutableURL("https://example.com/").host_ip = "192.0.2.1"  # ty: ignore[invalid-assignment] -- because we're testing exactly that


# ---------------------------------------------------------------------------
# is_valid_dns
# ---------------------------------------------------------------------------

class TestIsValidDNS:

    @pytest.mark.parametrize("host", [
        "example.com",
        "EXAMPLE.com",
        "example.com.",
        "localhost",
        "münchen.de",
        "xn--mnchen-3ya.de",
        "_dmarc.example.com",
        "a_b.example",
        "3com.example",
        "1.2.0.192.in-addr.arpa",
        "a" * 63 + ".example",
        ".".join(["a" * 63] * 3 + ["b" * 61]),          # 253 characters
        ".".join(["a" * 63] * 3 + ["b" * 61]) + ".",
    ])
    def test_valid(self, host):
        assert MutableURL.from_parts(host=host).is_valid_dns is True

    @pytest.mark.parametrize("host", [
        None,
        "",
        ".",
        "a..b",
        ".example.com",
        "example.com..",
        "a" * 64 + ".example",
        ".".join(["a" * 63] * 3 + ["b" * 62]),          # 254 characters
        "ü" * 50 + "." + ".".join(["a" * 63] * 3 + ["b" * 8]),  # 251, but 257 encoded
        "foo%20bar",
        "foo!bar",
        "foo bar",
        "example.com\n",
        "example.com:80",
        "-a.example",
        "a-.example",
        "192.0.2.1",
        "192.0.2.1.",
        "192.0.2.256",
        "127.1",
        "2130706433",
        "::1",
        "[2001:db8::1]",
        "[v1.a:b]",
    ])
    def test_invalid(self, host):
        assert MutableURL.from_parts(host=host).is_valid_dns is False

    def test_follows_mutation(self):
        u = MutableURL("https://example.com/")
        assert u.is_valid_dns
        u.host = "a..b"
        assert not u.is_valid_dns

    def test_read_only(self):
        with pytest.raises(AttributeError):
            MutableURL("https://example.com/").is_valid_dns = True  # ty: ignore[invalid-assignment] -- because we're testing exactly that


# ---------------------------------------------------------------------------
# configure_idna() hook
# ---------------------------------------------------------------------------

class TestConfigureIdna:
    """Tests for the module-level IDNA hook mechanism."""

    def test_configure_idna_affects_encode(self):
        sentinel = {}

        def fake_encode(host):
            sentinel['called_with'] = host
            return "fake-encoded.example"

        mutable_url.configure_idna(encode=fake_encode, decode=mutable_url._default_decode_host)
        u = MutableURL("https://example.com/")
        u.hostname = "münchen.de"

        assert sentinel['called_with'] == "münchen.de"
        assert u.host == "fake-encoded.example"

    def test_configure_idna_affects_decode(self):
        sentinel = {}

        def fake_decode(host):
            sentinel['called_with'] = host
            return "fake-decoded.example"

        mutable_url.configure_idna(encode=mutable_url._default_encode_host, decode=fake_decode)
        u = MutableURL("https://xn--mnchen-3ya.de/")
        result = u.hostname

        assert sentinel['called_with'] == "xn--mnchen-3ya.de"
        assert result == "fake-decoded.example"

    def test_configure_idna_affects_parse_time_encode(self):
        """Hooks must be consulted when parsing a URL, not just on property access."""
        calls = []

        def recording_encode(host):
            calls.append(host)
            return mutable_url._default_encode_host(host)

        mutable_url.configure_idna(encode=recording_encode, decode=mutable_url._default_decode_host)
        MutableURL("https://münchen.de/")
        assert any("münchen" in (c or "") for c in calls)

    def test_reset_to_defaults_restores_behaviour(self):
        mutable_url.configure_idna(
            encode=lambda h: "broken",
            decode=lambda h: "broken",
        )
        _reset_idna_hooks()
        u = MutableURL("https://example.com/")
        u.hostname = "münchen.de"
        assert u.host == "xn--mnchen-3ya.de"

    # --- Hooks are only called when there is something to convert ---
    #
    # Guarding against hosts which are not IDNs is the library's job, so that
    # callers can supply a bare codec.  These hooks fail if called at all.

    @pytest.fixture
    def forbidden_hooks(self):
        def forbidden(host):
            raise AssertionError(f"IDNA hook called for {host!r}")

        mutable_url.configure_idna(encode=forbidden, decode=forbidden)

    @pytest.mark.parametrize("url, expected_host", [
        ("https://192.0.2.1/",             "192.0.2.1"),
        ("https://192.0.2.1:8080/",        "192.0.2.1"),
        ("https://[::1]/",                 "[::1]"),
        ("https://[2001:db8::1]:8080/x",   "[2001:db8::1]"),
        ("https://[::ffff:192.0.2.1]/",    "[::ffff:192.0.2.1]"),
        ("https://www.example.com/",       "www.example.com"),
        ("https://_dmarc.a_b.example/",    "_dmarc.a_b.example"),
        ("/just/path",                     None),
        ("mailto:user@example.com",        None),
        ("",                               None),
    ])
    def test_hooks_not_called_when_parsing(self, forbidden_hooks, url, expected_host):
        u = MutableURL(url)
        assert u.host == expected_host
        assert u.hostname == expected_host
        assert str(u) == url

    @pytest.mark.parametrize("host", [
        "192.0.2.1",
        "[::1]",
        "[2001:db8::1]",
        "www.example.com",
        "a_b.example",
        "",
        None,
    ])
    def test_hooks_not_called_via_hostname(self, forbidden_hooks, host):
        expected = host or None     # an empty host is stored as None
        u = MutableURL("https://placeholder.example/")
        u.hostname = host
        assert u.host == expected
        assert u.hostname == expected

        u2 = MutableURL.from_parts(scheme="https", hostname=host)
        assert u2.host == expected
        assert u2.hostname == expected

    def test_encode_hook_not_called_for_already_encoded(self):
        def forbidden(host):
            raise AssertionError(f"encode hook called for {host!r}")

        mutable_url.configure_idna(encode=forbidden, decode=lambda h: "decoded.example")
        u = MutableURL("https://xn--mnchen-3ya.de/")
        assert u.host == "xn--mnchen-3ya.de"
        assert u.hostname == "decoded.example"

    @pytest.mark.parametrize("ace_host", [
        "xn--mnchen-3ya.de",
        "www.xn--mnchen-3ya.de",
        "XN--mnchen-3ya.de",
    ])
    def test_decode_hook_called_for_any_ace_label(self, ace_host):
        mutable_url.configure_idna(encode=lambda h: h, decode=lambda h: "decoded.example")
        assert MutableURL.from_parts(host=ace_host).hostname == "decoded.example"

    def test_hook_errors_propagate(self):
        """What to do about an unconvertible hostname is the hook's decision."""
        def refuse(host):
            raise UnicodeError(f"refused {host}")

        mutable_url.configure_idna(encode=refuse, decode=refuse)
        with pytest.raises(UnicodeError, match="refused"):
            MutableURL("https://münchen.de/")
        u = MutableURL("https://xn--mnchen-3ya.de/")
        with pytest.raises(UnicodeError, match="refused"):
            _ = u.hostname

    # --- IDNA2008 via the real 'idna' package (skipped if not installed) ---

    @pytest.fixture
    def idna2008_hooks(self):
        """The hooks exactly as documented for callers, with no guards."""
        idna = pytest.importorskip("idna")
        mutable_url.configure_idna(
            encode=lambda h: idna.encode(h, uts46=True).decode('ascii'),
            decode=idna.decode,
        )
        yield idna

    @pytest.mark.parametrize("url, host, hostname", [
        ("https://straße.example/x",   "xn--strae-oqa.example",  "straße.example"),
        ("https://Straße.example/x",   "xn--strae-oqa.example",  "straße.example"),
        ("https://192.0.2.1/x",        "192.0.2.1",              "192.0.2.1"),
        ("https://[2001:db8::1]/x",    "[2001:db8::1]",          "[2001:db8::1]"),
        ("https://a_b.example/x",      "a_b.example",            "a_b.example"),
        ("/x",                         None,                     None),
        ("",                           None,                     None),
    ])
    def test_idna2008_documented_hooks(self, idna2008_hooks, url, host, hostname):
        u = MutableURL(url)
        assert u.host == host
        assert u.hostname == hostname

    def test_idna2008_maps_non_ascii_digits(self, idna2008_hooks):
        u = MutableURL("https://\uff11\uff19\uff12.\uff10.\uff12.\uff11/")
        assert u.host == "192.0.2.1"

    def test_idna2008_hostname_setter_maps_case(self, idna2008_hooks):
        u = MutableURL("https://example.com/")
        u.hostname = "Straße.example"
        assert u.host == "xn--strae-oqa.example"

    def test_sharp_s_idna2008_preserves_as_punycode(self, idna2008_hooks):
        u = MutableURL("https://example.com/")
        u.hostname = "faß.de"
        assert u.host == "xn--fa-hia.de"

    def test_sharp_s_idna2003_vs_idna2008_differ(self, idna2008_hooks):
        u_2008 = MutableURL("https://example.com/")
        u_2008.hostname = "faß.de"
        ace_2008 = u_2008.host

        _reset_idna_hooks()

        u_2003 = MutableURL("https://example.com/")
        u_2003.hostname = "faß.de"
        ace_2003 = u_2003.host

        assert ace_2003 == "fass.de"
        assert ace_2008 == "xn--fa-hia.de"
        assert ace_2003 != ace_2008

    def test_emoji_domain_idna2008_rejected(self, idna2008_hooks):
        """IDNA2008 expressly prohibits emoji; the codec's error reaches the caller."""
        u = MutableURL("https://example.com/")
        with pytest.raises(idna2008_hooks.IDNAError):
            u.hostname = "☃.com"
        assert u.host == "example.com"

    @pytest.mark.parametrize("result", ["☃.com", ""])
    def test_encode_hook_must_return_ascii(self, result):
        """A hook cannot decline to encode, because a host is always ASCII."""
        mutable_url.configure_idna(
            encode=lambda h: result, decode=mutable_url._default_decode_host)
        u = MutableURL("https://example.com/")
        with pytest.raises(ValueError, match="cannot be encoded"):
            u.host = "☃.com"
        assert u.host == "example.com"

    def test_emoji_domain_idna2003_encodes_snowman(self):
        """stdlib IDNA2003 is more permissive than IDNA2008: encodes the snowman."""
        u = MutableURL("https://example.com/")
        u.hostname = "☃.com"
        assert u.host == "xn--n3h.com"


# ---------------------------------------------------------------------------
# query_params / query_params_list / query_params_multi
# ---------------------------------------------------------------------------

class TestQueryParams:

    # -- parsing: None vs "" distinction -------------------------------------

    @pytest.mark.parametrize("url, expected_list", [
        # typical key=value
        ("https://example.com/?q=hello",
         [("q", "hello")]),
        # valueless param (no '=' sign) → None
        ("https://example.com/?flag",
         [("flag", None)]),
        # '=' present but empty value → ""
        ("https://example.com/?x=",
         [("x", "")]),
        # mix of all three forms
        ("https://example.com/?a=1&flag&empty=",
         [("a", "1"), ("flag", None), ("empty", "")]),
        # no query string at all
        ("https://example.com/",
         []),
        # empty query string (bare '?')
        ("https://example.com/?",
         []),
    ])
    def test_query_params_list_basic(self, url, expected_list):
        assert MutableURL(url).query_params_list == expected_list

    # -- repeated keys -------------------------------------------------------

    def test_repeated_keys_query_params_list_preserves_all(self):
        u = MutableURL("https://example.com/?color=red&color=blue&lang=en")
        assert u.query_params_list == [
            ("color", "red"), ("color", "blue"), ("lang", "en"),
        ]

    def test_repeated_keys_query_params_last_wins(self):
        u = MutableURL("https://example.com/?color=red&color=blue&lang=en")
        assert u.query_params == {"color": "blue", "lang": "en"}

    def test_repeated_keys_query_params_multi(self):
        u = MutableURL("https://example.com/?color=red&color=blue&lang=en")
        assert u.query_params_multi == {"color": ["red", "blue"], "lang": ["en"]}

    def test_repeated_key_with_none_value_in_multi(self):
        u = MutableURL("https://example.com/?flag&flag=yes")
        assert u.query_params_multi == {"flag": [None, "yes"]}

    # -- decoding: unquote_plus ----------------------------------------------

    def test_percent_encoded_key_and_value_decoded(self):
        u = MutableURL("https://example.com/?hel%20lo=wor%20ld")
        assert u.query_params == {"hel lo": "wor ld"}

    def test_plus_decoded_as_space(self):
        u = MutableURL("https://example.com/?q=hello+world&name=foo+bar")
        assert u.query_params == {"q": "hello world", "name": "foo bar"}

    def test_percent_encoded_plus_stays_as_plus(self):
        # %2B in the raw query is a literal '+', not a space
        u = MutableURL("https://example.com/?sym=%2B")
        assert u.query_params == {"sym": "+"}

    def test_unicode_percent_encoded_decoded(self):
        u = MutableURL("https://example.com/?city=M%C3%BCnchen")
        assert u.query_params == {"city": "München"}

    # -- writing via query_params (dict) -------------------------------------

    def test_set_query_params_dict_simple(self):
        u = MutableURL("https://example.com/")
        u.query_params = {"x": "hello world", "y": "1"}
        assert u.query_params == {"x": "hello world", "y": "1"}

    def test_set_query_params_dict_none_value_no_equals(self):
        u = MutableURL("https://example.com/")
        u.query_params = {"flag": None}
        assert u.query == "flag"

    def test_set_query_params_dict_empty_string_value_has_equals(self):
        u = MutableURL("https://example.com/")
        u.query_params = {"x": ""}
        assert u.query == "x="

    def test_set_query_params_dict_spaces_encoded_as_plus(self):
        u = MutableURL("https://example.com/")
        u.query_params = {"q": "hello world"}
        assert u.query == "q=hello+world"

    def test_set_query_params_dict_empty_clears_query(self):
        u = MutableURL("https://example.com/?q=1")
        u.query_params = {}
        assert u.query is None

    def test_set_query_params_dict_replaces_all(self):
        u = MutableURL("https://example.com/?old=gone")
        u.query_params = {"new": "here"}
        assert u.query_params == {"new": "here"}

    # -- writing via query_params_list ---------------------------------------

    def test_set_query_params_list_preserves_order_and_repeats(self):
        u = MutableURL("https://example.com/")
        u.query_params_list = [("color", "red"), ("color", "blue"), ("flag", None)]
        assert u.query_params_list == [("color", "red"), ("color", "blue"), ("flag", None)]

    def test_set_query_params_list_empty_clears_query(self):
        u = MutableURL("https://example.com/?q=1")
        u.query_params_list = []
        assert u.query is None

    def test_set_query_params_list_none_value_no_equals_sign(self):
        u = MutableURL("https://example.com/")
        u.query_params_list = [("flag", None), ("x", "1")]
        assert u.query == "flag&x=1"

    def test_set_query_params_list_empty_string_value_has_equals(self):
        u = MutableURL("https://example.com/")
        u.query_params_list = [("x", ""), ("y", "2")]
        assert u.query == "x=&y=2"

    # -- round-trips ---------------------------------------------------------

    def test_dict_roundtrip(self):
        u = MutableURL("https://example.com/")
        original = {"q": "hello world", "lang": "en", "flag": None, "empty": ""}
        u.query_params = original
        assert u.query_params == original

    def test_list_roundtrip(self):
        u = MutableURL("https://example.com/")
        original = [("color", "red"), ("color", "blue"), ("flag", None), ("x", "")]
        u.query_params_list = original
        assert u.query_params_list == original

    def test_query_params_does_not_affect_other_fields(self):
        u = MutableURL("https://user:pass@example.com:8080/path#frag")
        u.query_params = {"k": "v"}
        assert u.scheme   == "https"
        assert u.username == "user"
        assert u.password == "pass"
        assert u.host     == "example.com"
        assert u.port     == 8080
        assert u.path     == "/path"
        assert u.fragment == "frag"

    # -- subscript assignment via query_params[key] = value -----------------

    def test_subscript_assign_no_params_yet(self):
        """Subscript assignment works when the URL has no query string at all."""
        u = MutableURL("https://example.com/")
        assert u.query is None
        u.query_params['x'] = 'hello'
        assert u.query_params == {'x': 'hello'}
        assert u.query == 'x=hello'

    def test_subscript_assign_new_param(self):
        """Subscript assignment adds a key that does not yet exist."""
        u = MutableURL("https://example.com/?existing=1")
        u.query_params['new'] = 'added'
        assert u.query_params == {'existing': '1', 'new': 'added'}

    def test_subscript_assign_change_param(self):
        """Subscript assignment updates an existing key."""
        u = MutableURL("https://example.com/?x=old")
        u.query_params['x'] = 'new'
        assert u.query_params == {'x': 'new'}

    def test_subscript_assign_int_coerced_to_str(self):
        """Non-string values are coerced to str; u.query_params['foo'] = 3 must work."""
        # TODO: determine if we wish to relax the typing to allow this somehow,
        # while still preserving the invariant that what we allow _out_ is guaranteed to
        # be a str and callers do not need to handle the types: we fixed the type on the way in.
        u = MutableURL("https://example.com/")
        u.query_params['foo'] = 3  # ty: ignore[invalid-assignment]
        assert u.query_params == {'foo': '3'}

    def test_subscript_assign_none_produces_valueless_param(self):
        """Assigning None via subscript produces a key-only (no '=') parameter."""
        u = MutableURL("https://example.com/")
        u.query_params['flag'] = None
        assert u.query == 'flag'
        assert u.query_params == {'flag': None}

    # -- query_params_multi is read-only -------------------------------------

    def test_query_params_multi_has_no_setter(self):
        u = MutableURL("https://example.com/")
        with pytest.raises(AttributeError):
            u.query_params_multi = {"k": ["v"]}  # ty: ignore[invalid-assignment] -- because we're testing exactly that


# ---------------------------------------------------------------------------
# MutableURL.from_parts
# ---------------------------------------------------------------------------

class TestFromParts:

    def test_basic_construction(self):
        u = MutableURL.from_parts(scheme="https", host="example.com", path="/api")
        assert str(u) == "https://example.com/api"

    def test_all_base_fields(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com", port=8080,
            path="/path", query="q=1", fragment="sec",
        )
        assert str(u) == "https://example.com:8080/path?q=1#sec"

    def test_all_none_produces_empty_url(self):
        u = MutableURL.from_parts()
        assert str(u) == ""

    def test_no_arguments_is_an_empty_url(self):
        u = MutableURL()
        assert str(u) == ""
        assert u == MutableURL("") == MutableURL.from_parts()
        u.scheme = "https"
        u.host = "example.com"
        assert str(u) == "https://example.com"

    def test_result_is_mutable(self):
        u = MutableURL.from_parts(scheme="https", host="example.com", path="/")
        u.port = 8080
        assert str(u) == "https://example.com:8080/"

    # -- host / hostname mutual exclusion -------------------------------------

    def test_hostname_idna_encoded(self):
        u = MutableURL.from_parts(scheme="https", hostname="münchen.de", path="/")
        assert u.host == "xn--mnchen-3ya.de"
        assert u.hostname == "münchen.de"

    def test_host_and_hostname_mutually_exclusive(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            MutableURL.from_parts(host="example.com", hostname="example.com")

    # -- auth / username / password mutual exclusion --------------------------

    def test_username_and_password(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com",
            username="user", password="pass", path="/",
        )
        assert u.username == "user"
        assert u.password == "pass"
        assert str(u) == "https://user:pass@example.com/"

    def test_username_only(self):
        u = MutableURL.from_parts(scheme="https", host="example.com", username="user", path="/")
        assert u.username == "user"
        assert u.password is None
        assert u.auth == "user"

    def test_password_without_username_bearer_token(self):
        """password-only auth produces ':token' userinfo, the form used by bearer-style REST APIs."""
        u = MutableURL.from_parts(
            scheme="https", host="api.example.com",
            password="mytoken", path="/v1/data",
        )
        assert u.username is None
        assert u.password == "mytoken"
        assert u.auth == ":mytoken"

    def test_username_percent_encoded(self):
        u = MutableURL.from_parts(scheme="https", host="example.com", username="user@corp", path="/")
        assert u.auth == "user%40corp"

    def test_password_colon_allowed_unencoded(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com",
            username="user", password="s3cr:t", path="/",
        )
        assert u.auth == "user:s3cr:t"

    def test_raw_auth_stored_verbatim(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com",
            auth="user%40corp:s3cr%3At", path="/",
        )
        assert u.username == "user@corp"
        assert u.password == "s3cr:t"

    def test_auth_mutually_exclusive_with_username(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            MutableURL.from_parts(auth="user:pass", username="user")

    def test_auth_mutually_exclusive_with_password(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            MutableURL.from_parts(auth="user:pass", password="pass")

    # -- query / query_params / query_params_list mutual exclusion ------------

    def test_raw_query(self):
        u = MutableURL.from_parts(scheme="https", host="example.com", path="/", query="q=1&flag")
        assert u.query == "q=1&flag"

    def test_query_params_dict(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com", path="/",
            query_params={"q": "hello world", "lang": "en"},
        )
        assert u.query_params == {"q": "hello world", "lang": "en"}

    def test_query_params_dict_empty_omits_query(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com", path="/", query_params={},
        )
        assert u.query is None

    def test_query_params_list_preserves_order_and_repeats(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com", path="/",
            query_params_list=[("color", "red"), ("color", "blue"), ("flag", None)],
        )
        assert u.query_params_list == [("color", "red"), ("color", "blue"), ("flag", None)]

    def test_query_params_list_empty_omits_query(self):
        u = MutableURL.from_parts(
            scheme="https", host="example.com", path="/", query_params_list=[],
        )
        assert u.query is None

    def test_query_and_query_params_mutually_exclusive(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            MutableURL.from_parts(query="q=1", query_params={"q": "1"})

    def test_query_and_query_params_list_mutually_exclusive(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            MutableURL.from_parts(query="q=1", query_params_list=[("q", "1")])

    def test_query_params_and_query_params_list_mutually_exclusive(self):
        with pytest.raises(ValueError, match="mutually exclusive"):
            MutableURL.from_parts(query_params={"q": "1"}, query_params_list=[("q", "1")])

    # -- equivalence with parse -----------------------------------------------

    def test_from_parts_matches_parse(self):
        """from_parts must produce the same URL string as parsing an equivalent URL."""
        url_str = "https://user:pass@example.com:443/path?q=hello+world#section"
        parsed = MutableURL(url_str)
        built = MutableURL.from_parts(
            scheme="https", username="user", password="pass",
            host="example.com", port=443, path="/path",
            query_params={"q": "hello world"}, fragment="section",
        )
        assert str(parsed) == str(built)

    def test_eq_init_vs_from_parts(self):
        """Objects constructed via __init__ and from_parts compare equal when equivalent."""
        url_str = "https://user:pass@example.com:443/path?q=hello+world#section"
        parsed = MutableURL(url_str)
        built = MutableURL.from_parts(
            scheme="https", username="user", password="pass",
            host="example.com", port=443, path="/path",
            query_params={"q": "hello world"}, fragment="section",
        )
        assert parsed == built

    def test_eq_reflexive(self):
        u = MutableURL("https://example.com/path?q=1")
        assert u == u  # noqa: PLR0124 -- deliberately testing reflexivity (vs test_eq_same_url)

    def test_eq_same_url(self):
        url = "https://example.com/path?q=1"
        a = MutableURL(url)
        b = MutableURL(url)
        assert a is not b
        assert a == b

    def test_eq_different_urls_not_equal(self):
        assert MutableURL("https://example.com/") != MutableURL("https://other.com/")


# ---------------------------------------------------------------------------
# Display: ustr() and format specs
# ---------------------------------------------------------------------------

class TestUstr:

    BOOKS = "https://xn--bcher-kva.example/caf%C3%A9?q=a%26b"

    @pytest.mark.parametrize("url, expected", [
        (BOOKS, "https://bücher.example/café?q=a%26b"),
        ("https://xn--bcher-kva.example:8080/", "https://bücher.example:8080/"),
        ("https://e.example/%E6%97%A5%E6%9C%AC?%C3%A9=%C3%BC#%D0%96",
         "https://e.example/日本?é=ü#Ж"),
        ("/%C3%A9", "/é"),
        ("mailto:%C3%A9@example.com", "mailto:é@example.com"),
        ("", ""),
        # already raw
        ("https://e.example/café", "https://e.example/café"),
        # e with a combining accent, and an accent on a decoded letter
        ("/cafe%CC%81", "/cafe\u0301"),
        ("/%D0%B8%CC%86", "/\u0438\u0306"),
    ])
    def test_decodes(self, url, expected):
        assert MutableURL(url).ustr() == expected

    @pytest.mark.parametrize("url", [
        "https://example.com/a?b=c#d",
        "https://[::1]:8080/",
        "https://192.0.2.1/",
        "/%2F%20%25C3%25A9%3F%0A",      # ASCII, including an escaped "%"
        "/caf%E9",                      # Latin-1
        "/%c3%28%ff",                   # invalid UTF-8, lowercase
        "/%ED%A0%80",                   # surrogate
        "/%C0%AF",                      # overlong "/"
        "/100%",                        # stray "%"
        "/%C2%A0%E3%80%80",             # no-break and ideographic spaces
        "/%C2%85%E2%80%A8",             # C1 control, line separator
        "/%E2%80%AE%E2%81%A6%D8%9C",    # text direction controls
        "/a%E2%80%8Bb%C2%ADc",          # zero-width space, soft hyphen
        "/%E3%85%A4%EF%B8%8F%E2%A0%80", # Hangul filler, variation selector, blank Braille
        "/%EE%80%80",                   # private use
        "/%CC%B8",                      # combining mark on a delimiter ...
        "/a%20%CC%B8",                  # ... or on the last digit of an escape
    ])
    def test_unchanged(self, url):
        assert MutableURL(url).ustr() == url

    def test_mixed_valid_and_invalid_utf8(self):
        assert MutableURL("/%c3%a9%e9%C3%A9").ustr() == "/é%e9é"

    @pytest.mark.parametrize("host_only", [True, False])
    @pytest.mark.parametrize("raw, escaped", [
        ("\u202e", "%E2%80%AE"), (" ", "%20"), ("\x1b", "%1B"), ("\udc80", "%ED%B2%80"),
    ])
    def test_escapes_unsafe_raw_characters(self, raw, escaped, host_only):
        u = MutableURL.from_parts(scheme="https", host="e.example", path=f"/a{raw}b")
        assert u.ustr(host_only=host_only) == f"https://e.example/a{escaped}b"

    def test_host_only(self):
        assert (MutableURL(self.BOOKS).ustr(host_only=True)
                == "https://bücher.example/caf%C3%A9?q=a%26b")

    def test_host_only_is_keyword_only(self):
        with pytest.raises(TypeError):
            MutableURL(self.BOOKS).ustr(True)  # ty: ignore[too-many-positional-arguments]

    def test_does_not_modify(self):
        u = MutableURL(self.BOOKS)
        u.ustr()
        assert str(u) == self.BOOKS

    @pytest.mark.parametrize("auth", ["example.com%E2%88%95@", "example.com\u2215@"])
    def test_userinfo_stays_encoded(self, auth):
        # U+2215 looks like "/", which would make example.com look like the host.
        assert (MutableURL(f"https://{auth}evil.example/").ustr()
                == "https://example.com%E2%88%95@evil.example/")

    @pytest.mark.parametrize("label", [
        "example\u2215login",           # division slash
        "example\u2571login",           # box drawing
        "example\u3002com",             # ideographic full stop
        "a\ua789b",                     # modifier letter colon
    ])
    def test_host_resembling_url_syntax_stays_ace(self, label):
        host = "xn--" + label.encode("punycode").decode() + ".example"
        assert MutableURL(f"https://{host}/%C3%A9").ustr() == f"https://{host}/é"

    @pytest.mark.parametrize("decoded", [
        "", "évil.example/x", "é@evil.example", "é.evil.example", "é\u202e.example",
        "é .example", "\u0301.example", "é%2F.example",
    ])
    def test_misleading_hook_output_not_shown(self, decoded):
        mutable_url.configure_idna(encode=lambda h: h, decode=lambda h: decoded)
        assert MutableURL("https://xn--9ca.example/").ustr() == "https://xn--9ca.example/"

    def test_undecodable_host_shows_ace(self):
        def refuse(host):
            raise ValueError(host)
        mutable_url.configure_idna(encode=refuse, decode=refuse)
        assert MutableURL(self.BOOKS).ustr() == "https://xn--bcher-kva.example/café?q=a%26b"

    @pytest.mark.parametrize("host", ["☃.example", "l·l.example", "例え・テスト.example"])
    def test_host_symbols_and_needed_punctuation(self, host):
        assert MutableURL(f"https://{host}/").ustr() == f"https://{host}/"

    @pytest.mark.parametrize("spec, expected", [
        ("",      BOOKS),
        ("s",     BOOKS),
        ("u",     "https://bücher.example/café?q=a%26b"),
        ("uh",    "https://bücher.example/caf%C3%A9?q=a%26b"),
        (">50",   "   " + BOOKS),
        (">40u",  "     https://bücher.example/café?q=a%26b"),
        ("*<42uh", "https://bücher.example/caf%C3%A9?q=a%26b**"),
        ("u<40u", "https://bücher.example/café?q=a%26buuuuu"),
        (".8u",   "https://"),
    ])
    def test_format(self, spec, expected):
        assert format(MutableURL(self.BOOKS), spec) == expected

    @pytest.mark.parametrize("spec", ["h", "d", "uu", "hu", "us", "su", "suh", "U", ">60x"])
    def test_format_unknown_type(self, spec):
        with pytest.raises(ValueError):
            format(MutableURL(self.BOOKS), spec)


class TestRedaction:

    URL = "https://phil:s3cret@xn--bcher-kva.example/%C3%A9?password=q"

    @pytest.mark.parametrize("auth, no_password, no_auth", [
        ("phil:s3cret",   "phil:***@", "***@"),
        ("phil:a:b",      "phil:***@", "***@"),
        ("phil:",         "phil:***@", "***@"),
        ("token",         "token@",    "***@"),
        (":token",        ":***@",     "***@"),
        ("a%3Ab:c",       "a%3Ab:***@", "***@"),
        (None,            "",          ""),
    ])
    def test_redact(self, auth, no_password, no_auth):
        u = MutableURL.from_parts(scheme="https", auth=auth, host="example.com")
        original = str(u)
        assert u.ustr(redact_password=True) == f"https://{no_password}example.com"
        assert u.ustr(redact_auth=True) == f"https://{no_auth}example.com"
        assert u.ustr(redact_auth=True, redact_password=True) == u.ustr(redact_auth=True)
        assert str(u) == original

    @pytest.mark.parametrize("spec, expected", [
        ("-a",     "https://***@xn--bcher-kva.example/%C3%A9?password=q"),
        ("-p",     "https://phil:***@xn--bcher-kva.example/%C3%A9?password=q"),
        ("u-a",    "https://***@bücher.example/é?password=q"),
        ("u-p",    "https://phil:***@bücher.example/é?password=q"),
        ("uh-a",   "https://***@bücher.example/%C3%A9?password=q"),
        ("uh-p",   "https://phil:***@bücher.example/%C3%A9?password=q"),
        (">41u-a", "  https://***@bücher.example/é?password=q"),
        ("-<41u-a", "https://***@bücher.example/é?password=q--"),
        (".11-a",  "https://***"),
    ])
    def test_format(self, spec, expected):
        assert format(MutableURL(self.URL), spec) == expected

    def test_repr_always_redacts(self):
        u = MutableURL(self.URL)
        assert repr(u) == "MutableURL('https://***@xn--bcher-kva.example/%C3%A9?password=q')"
        assert "auth='***'" in repr(u._u)
        assert "s3cret" not in repr(u._u)

    def test_repr_without_auth(self):
        u = MutableURL("https://example.com/")
        assert repr(u) == "MutableURL('https://example.com/')"
        assert "auth=None" in repr(u._u)

    @pytest.mark.parametrize("url, message", [
        ("https://phil:s3cret@e\u2100.example/", "malformed host"),
        ("https://phil:s3cret@[zz]/",            "malformed host"),
        ("https://phil:[s3cret@example.com/",    "malformed host"),
        ("https://phil:x[s3cret]/y@example.com/", "malformed host"),
        # an unescaped "/" ends the authority, so the password looks like a port
        ("https://phil:s3cret/x@example.com/",   "port"),
        ("https://phil:s3cret@example.com:x/",   "port"),
        ("https://phil:s3cret@example.com:65536/", "port"),
    ])
    def test_parse_errors_do_not_quote_credentials(self, url, message):
        with pytest.raises(ValueError, match=message) as excinfo:
            MutableURL(url)
        err = excinfo.value
        printed = "".join(traceback.format_exception(type(err), err, err.__traceback__))
        assert "s3cret" not in printed
        # urllib's error might have them, so is not printed, but is there to debug with.
        assert err.__suppress_context__
        assert isinstance(err.__context__, ValueError)

    @pytest.mark.parametrize("spec", ["-", "a", "p", "ua", "-u", "-au", "-a-p", "-ap", "-x", "h-a"])
    def test_format_unknown_redaction(self, spec):
        with pytest.raises(ValueError):
            format(MutableURL(self.URL), spec)


class ApiURL(MutableURL):
    REDACT_QUERY_PARAMS = frozenset({"token"})


class TestRedactQueryParams:

    @pytest.mark.parametrize("query, expected", [
        ("token=abc&page=2",     "token=***&page=2"),
        ("token=a&x=1&token=b",  "token=***&x=1&token=***"),
        ("Token=a&%74oken=b",    "Token=***&%74oken=***"),
        ("token=a=b;c",          "token=***"),
        ("token=",               "token=***"),
        ("token",                "token"),          # no value to hide
        ("tokens=a&x=token",     "tokens=a&x=token"),
        ("&&x=%2f+%2F&token=a&", "&&x=%2f+%2F&token=***&"),
    ])
    def test_redacted_query(self, query, expected):
        u = ApiURL(f"https://e.example/?{query}")
        assert f"{u:-a}" == f"{u:-p}" == f"https://e.example/?{expected}"
        assert repr(u) == f"MutableURL('https://e.example/?{expected}')"
        assert str(u) == f"{u}" == f"https://e.example/?{query}"

    def test_ustr(self):
        u = ApiURL("https://phil:s3cret@e.example/?%C3%A9=%C3%A9&token=%C3%A9")
        assert u.ustr(redact_auth=True) == f"{u:u-a}" == "https://***@e.example/?é=é&token=***"
        assert u.ustr(redact_password=True) == "https://phil:***@e.example/?é=é&token=***"
        assert u.ustr() == "https://phil:s3cret@e.example/?é=é&token=é"

    def test_none_by_default(self):
        assert f"{MutableURL('/?token=a&password=b'):-a}" == "/?token=a&password=b"

    def test_object_adds_to_class(self):
        u = ApiURL("/?token=a&sig=b&KEY=c&page=2")
        u.add_redacted_query_params("sig")
        u.add_redacted_query_params("key", "absent")
        u.add_redacted_query_params()
        assert f"{u:-a}" == "/?token=***&sig=***&KEY=***&page=2"
        assert f"{ApiURL('/?sig=b'):-a}" == "/?sig=b"

    def test_names_are_decoded_form(self):
        u = MutableURL("/?api+key=a&%C3%89t%C3%A9=b")
        u.add_redacted_query_params("api key", "été")
        assert f"{u:-a}" == "/?api+key=***&%C3%89t%C3%A9=***"

    def test_survives_changes_to_url(self):
        u = MutableURL.from_parts(path="/")
        u.add_redacted_query_params("token")
        u.query_params = {"token": "a", "page": "2"}
        u.host = "e.example"
        assert f"{u:-a}" == "//e.example/?token=***&page=2"

    def test_does_not_affect_equality(self):
        u = MutableURL("/?token=a")
        u.add_redacted_query_params("token")
        assert u == MutableURL("/?token=a")

    @pytest.mark.parametrize("copier", [
        copy.copy, copy.deepcopy, lambda u: pickle.loads(pickle.dumps(u)),
    ])
    def test_copies_are_independent(self, copier):
        u = MutableURL("/?token=a&sig=b")
        u.add_redacted_query_params("token")
        other = copier(u)
        other.add_redacted_query_params("sig")
        assert f"{other:-a}" == "/?token=***&sig=***"
        assert f"{u:-a}" == "/?token=***&sig=b"

    def test_subclass_replaces_or_extends(self):
        class Replaces(ApiURL):
            REDACT_QUERY_PARAMS = frozenset({"sig"})

        class Extends(ApiURL):
            REDACT_QUERY_PARAMS = ApiURL.REDACT_QUERY_PARAMS | {"sig"}

        assert f"{Replaces('/?token=a&sig=b'):-a}" == "/?token=a&sig=***"
        assert f"{Extends('/?token=a&sig=b'):-a}" == "/?token=***&sig=***"

    @pytest.mark.parametrize("names", ["token", b"token", ["token"], iter(["token"]), None, {1}])
    def test_class_variable_must_be_a_set_of_str(self, names, monkeypatch):
        with pytest.raises(TypeError, match="query parameter name"):
            type("BadURL", (MutableURL,), {"REDACT_QUERY_PARAMS": names})
        # Also if assigned later: better to fail than to show a secret.
        monkeypatch.setattr(ApiURL, "REDACT_QUERY_PARAMS", names)
        with pytest.raises(TypeError, match="query parameter name"):
            repr(ApiURL("/?token=a"))

    def test_added_names_must_be_str(self):
        u = MutableURL("/?token=a&sig=b")
        with pytest.raises(TypeError):
            u.add_redacted_query_params("sig", 1)  # ty: ignore[invalid-argument-type]
        assert f"{u:-a}" == "/?token=a&sig=b"

    def test_internal_repr_hides_query(self):
        assert "abc" not in repr(MutableURL("/?token=abc")._u)


# ---------------------------------------------------------------------------
# __all__ and public surface
# ---------------------------------------------------------------------------

class TestPublicSurface:

    def test_mutableurl_exported(self):
        assert "MutableURL" in mutable_url.__all__

    def test_configure_idna_exported(self):
        assert "configure_idna" in mutable_url.__all__

    def test_version_is_that_of_the_installed_package(self):
        assert mutable_url.__version__ == importlib.metadata.version("mutable-url")

    def test_dir_adds_version_to_the_usual_names(self):
        assert set(dir(mutable_url)) == {*vars(mutable_url), "__version__"}

    def test_unknown_module_attribute_still_raises(self):
        assert not hasattr(mutable_url, "no_such_name")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
