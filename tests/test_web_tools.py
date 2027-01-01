"""web_fetch / web_search: extraction, caps, SSRF guard, permissions.

A local HTTP server stands in for the public web: the resolver seam maps
a fake public hostname to a public IP (so the SSRF check runs for real)
while the connect seam dials the local server.  Literal loopback/private
URLs and redirects to them use the production path and must be refused
before any connection.
"""
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from devagent import agent, project_settings
from devagent.tools import web
from devagent.tools.permissions import Decision, always_key, classify

PAGE = """<!doctype html><html><head><title>Docs &amp; Guide</title>
<style>body{color:red}</style><script>alert(1)</script></head>
<body><nav>menu links</nav><h1>Install</h1>
<p>Run <b>pip install</b> first.</p>
<p>See <a href="https://example.com/more">the reference</a>.</p>
<footer>copyright</footer></body></html>"""

SEARCH_HTML = """<html><body>
<div class="result"><a class="result__a"
  href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.example.com%2Fstart&amp;rut=x">
  Getting <b>Started</b></a>
<a class="result__snippet">Install &amp; configure in minutes.</a></div>
<div class="result"><a class="result__a" href="https://blog.example.com/post">
  Release notes</a>
<a class="result__snippet">What changed.</a></div>
</body></html>"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        routes = {
            "/page": (200, "text/html; charset=utf-8", PAGE),
            "/plain": (200, "text/plain", "just text\nsecond line"),
            "/big": (200, "text/plain", "x" * 5000),
            "/binary": (200, "application/octet-stream", "\x00\x01"),
            "/missing": (404, "text/html", "<title>no</title>"),
            "/redir": (302, "text/html", ""),
            "/redir-private": (302, "text/html", ""),
            "/redir-loop": (302, "text/html", ""),
            "/search": (200, "text/html", SEARCH_HTML),
        }
        status, ctype, body = routes.get(
            self.path.split("?")[0], (404, "text/plain", "nope"))
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if self.path == "/redir":
            self.send_header("Location", "/page")
        elif self.path == "/redir-private":
            self.send_header("Location", "http://127.0.0.1:9/admin")
        elif self.path == "/redir-loop":
            self.send_header("Location", "/redir-loop")
        data = body.encode("utf-8", "replace")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def server():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv.server_address[1]
    srv.shutdown()


def _seams(port):
    """Resolve any host to a public IP; connect to the local server."""
    def resolve(host, _port):
        return ["93.184.216.34"]
    def connect(ip, _port, use_tls, server_hostname, timeout):
        assert ip == "93.184.216.34"  # validated address is what we dial
        return socket.create_connection(("127.0.0.1", port), timeout=timeout)
    return resolve, connect


def test_fetch_extracts_readable_text(server):
    resolve, connect = _seams(server)
    out = web.web_fetch("http://public.test/page",
                        _resolve=resolve, _connect=connect)
    assert "untrusted web content" in out
    assert "URL: http://public.test/page" in out
    assert "Title: Docs & Guide" in out
    assert "Install" in out and "pip install" in out
    assert "https://example.com/more" in out
    assert "alert(1)" not in out and "menu links" not in out
    assert "copyright" not in out


def test_fetch_plain_text_and_caps(server):
    resolve, connect = _seams(server)
    out = web.web_fetch("http://public.test/plain",
                        _resolve=resolve, _connect=connect)
    assert "just text" in out
    out = web.web_fetch("http://public.test/big", max_chars=1000,
                        _resolve=resolve, _connect=connect)
    assert "text truncated at 1000 characters" in out
    assert out.count("x") >= 1000 and "x" * 1001 not in out


def test_fetch_redirect_and_errors(server):
    resolve, connect = _seams(server)
    out = web.web_fetch("http://public.test/redir",
                        _resolve=resolve, _connect=connect)
    assert "URL: http://public.test/page" in out
    with pytest.raises(web.WebError, match="HTTP 404"):
        web.web_fetch("http://public.test/missing",
                      _resolve=resolve, _connect=connect)
    with pytest.raises(web.WebError, match="unsupported content type"):
        web.web_fetch("http://public.test/binary",
                      _resolve=resolve, _connect=connect)
    with pytest.raises(web.WebError, match="too many redirects"):
        web.web_fetch("http://public.test/redir-loop",
                      _resolve=resolve, _connect=connect)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8899/",
    "http://[::1]/",
    "http://10.0.0.5/admin",
    "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data/",
    "file:///etc/passwd",
    "ftp://example.com/x",
    "https://user:pass@example.com/",
])
def test_fetch_blocks_non_public_and_bad_schemes(url):
    with pytest.raises(web.WebError):
        web.web_fetch(url)


def test_fetch_blocks_hostname_resolving_private(server):
    resolve = lambda host, port: ["10.1.2.3"]
    with pytest.raises(web.WebError, match="not a public address"):
        web.web_fetch("http://sneaky.test/", _resolve=resolve,
                      _connect=_seams(server)[1])
    # One private address among public ones still blocks (rebinding).
    resolve = lambda host, port: ["93.184.216.34", "127.0.0.1"]
    with pytest.raises(web.WebError, match="not a public address"):
        web.web_fetch("http://sneaky.test/", _resolve=resolve,
                      _connect=_seams(server)[1])


def test_redirect_to_private_blocked(server):
    resolve, connect = _seams(server)
    # First hop is the fake public host; the redirect target is a literal
    # loopback URL, resolved by the production resolver and refused.
    real_resolve = web._dns_resolve
    def mixed(host, port):
        return real_resolve(host, port) if host == "127.0.0.1" \
            else resolve(host, port)
    with pytest.raises(web.WebError, match="not a public address"):
        web.web_fetch("http://public.test/redir-private",
                      _resolve=mixed, _connect=connect)


def test_search_parses_fixture_html(server, monkeypatch):
    monkeypatch.setenv("DEVAGENT_WEB_SEARCH_URL",
                       "http://search.test/search?q={query}")
    resolve, connect = _seams(server)
    out = web.web_search("install guide", _resolve=resolve,
                         _connect=connect)
    assert "untrusted web content" in out
    assert "1. Getting Started" in out
    assert "https://docs.example.com/start" in out
    assert "Install & configure in minutes." in out
    assert "2. Release notes" in out
    assert "https://blog.example.com/post" in out


def test_search_no_results_is_clear_error(server, monkeypatch):
    monkeypatch.setenv("DEVAGENT_WEB_SEARCH_URL",
                       "http://search.test/plain?q={query}")
    resolve, connect = _seams(server)
    with pytest.raises(web.WebError, match="no parseable results"):
        web.web_search("x", _resolve=resolve, _connect=connect)


def test_permissions_ask_by_default_and_rules():
    decision, why = classify("web_fetch", {"url": "https://example.com/a"},
                             set(), rules=[])
    assert decision == Decision.ASK and "network" in why
    decision, _ = classify("web_search", {"query": "x"}, set(), rules=[])
    assert decision == Decision.ASK
    # "always" remembers one host / the search tool.
    assert always_key("web_fetch",
                      {"url": "https://example.com/a"}) == \
        "web_fetch:host:example.com"
    decision, _ = classify("web_fetch", {"url": "https://example.com/b"},
                           {"web_fetch:host:example.com"}, rules=[])
    assert decision == Decision.ALLOW
    decision, _ = classify("web_fetch", {"url": "https://other.com/b"},
                           {"web_fetch:host:example.com"}, rules=[])
    assert decision == Decision.ASK
    # Project rules by display name, URL/query glob.
    rules = [{"effect": "allow",
              "pattern": "WebFetch(https://docs.example.com/*)"},
             {"effect": "deny", "pattern": "WebSearch(secret*)"}]
    decision, _ = classify("web_fetch",
                           {"url": "https://docs.example.com/x"},
                           set(), rules=rules)
    assert decision == Decision.ALLOW
    decision, _ = classify("web_search", {"query": "secret plans"},
                           set(), rules=rules)
    assert decision == Decision.DENY
    # Hook matchers know the display names too.
    assert project_settings.hook_matches("WebFetch", "web_fetch")
    assert project_settings.hook_matches("web_*", "web_search")


def _call(name, args):
    import json
    return SimpleNamespace(
        id="c1", function=SimpleNamespace(
            name=name, arguments=json.dumps(args)))


def test_plan_mode_keeps_web_tools_but_still_asks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    names = [s["function"]["name"]
             for s in agent._specs_for_mode("plan")]
    assert "web_fetch" in names and "web_search" in names
    asked = []
    out = agent.dispatch(
        _call("web_fetch", {"url": "http://127.0.0.1:9/"}),
        lambda name, args, why: asked.append(name) or "no",
        mode="plan", settings=project_settings.empty_settings())
    assert asked == ["web_fetch"]  # read-only, but permission still asked
    assert "denied" in out
