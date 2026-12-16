"""Security: localhost-only servers, DNS-rebinding / cross-site blocking, private files, opting out of originals."""
import http.client
import io
from contextlib import redirect_stdout
import json
import os
import stat
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.setdefault("TOKENTRIM_HOME", tempfile.mkdtemp())  # never touch the real ~/.tokentrim

from tokentrim import Config, originals, security, settings, trim_request  # noqa: E402
from tokentrim.cli import main  # noqa: E402
from tokentrim.proxy import ResponseCache, make_handler  # noqa: E402
from tokentrim.ui import make_server  # noqa: E402

LOG = "\n".join(f"step {i}: compiled module_{i}.py in {i % 7}ms" for i in range(3000)) + "\nERROR: failed"


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


class Helpers(unittest.TestCase):
    def test_is_loopback(self):
        for h in ("localhost", "127.0.0.1", "127.8.9.1", "::1", "[::1]", "app.localhost", "LOCALHOST."):
            self.assertTrue(security.is_loopback(h), h)
        for h in ("0.0.0.0", "192.168.1.5", "evil.com", "localhost.evil.com", "", "::"):
            self.assertFalse(security.is_loopback(h), h)

    def test_check_request(self):
        ok = [{"Host": "127.0.0.1:8770"}, {"Host": "localhost"}, {"Host": "[::1]:8770"}, {},
              {"Host": "localhost:8790", "Origin": "http://localhost:8790"}]
        for h in ok:
            self.assertIsNone(security.check_request(h, True), h)
        bad = [{"Host": "evil.com:8770"}, {"Host": "127.0.0.1.nip.io"},
               {"Host": "localhost", "Origin": "https://evil.com"}, {"Host": "localhost", "Origin": "null"}]
        for h in bad:
            self.assertIsNotNone(security.check_request(h, True), h)
        self.assertIsNone(security.check_request({"Host": "myhost.lan"}, False))  # --allow-remote

    def test_check_bind(self):
        self.assertIsNone(security.check_bind("127.0.0.1", False))
        self.assertIsNotNone(security.check_bind("0.0.0.0", False))
        self.assertIsNone(security.check_bind("0.0.0.0", True))


@unittest.skipUnless(os.name == "posix", "POSIX permissions")
class PrivateFiles(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        originals.disable()

    def test_originals_are_owner_only(self):
        d = os.path.join(self.dir, "originals")
        originals.enable(d)
        oid = originals.save("secret=hunter2\n" * 3)
        self.assertEqual(_mode(d), 0o700)
        self.assertEqual(_mode(os.path.join(d, oid + ".txt")), 0o600)

    def test_cache_and_write_private(self):
        c = ResponseCache(os.path.join(self.dir, "cache"))
        c.put("k", 200, [], b"x")
        self.assertEqual(_mode(c.dir), 0o700)
        self.assertEqual(_mode(c._file("k")), 0o600)

    def test_settings_file_owner_only(self):
        settings.save(Config.from_level("safe"))
        self.assertEqual(_mode(settings.CONFIG_FILE), 0o600)
        self.assertEqual(_mode(settings.HOME), 0o700)

    def test_harden_tree_fixes_old_files(self):
        sub = os.path.join(self.dir, "originals")
        os.makedirs(sub)
        f = os.path.join(sub, "old.txt")
        open(f, "w").close()
        os.chmod(sub, 0o755)
        os.chmod(f, 0o644)
        self.assertGreaterEqual(security.harden_tree(self.dir), 2)
        self.assertEqual(_mode(sub), 0o700)
        self.assertEqual(_mode(f), 0o600)

    def test_open_private_tightens_existing_file(self):
        f = os.path.join(self.dir, "stats.jsonl")
        open(f, "w").close()
        os.chmod(f, 0o644)
        with security.open_private(f, "a") as fh:
            fh.write("x\n")
        self.assertEqual(_mode(f), 0o600)


class NoOriginals(unittest.TestCase):
    def test_no_lossy_cut_without_originals_in_requests(self):
        body = {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "a", "content": "\n".join(["PASSED test_x"] * 400)}]}]}
        cfg = Config.from_level("balanced", keep_originals=False)
        out = json.dumps(trim_request(body, cfg).body)
        self.assertNotIn("tokentrim show", out)

    def test_cli_flag_writes_nothing(self):
        home = settings.HOME
        before = set(os.listdir(os.path.join(home, "originals"))) if os.path.isdir(os.path.join(home, "originals")) \
            else set()
        path = os.path.join(tempfile.mkdtemp(), "log.txt")
        with open(path, "w") as f:
            f.write(LOG)
        try:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["trim", "-q", "--no-originals", path]), 0)
            self.assertIn("ERROR: failed", out.getvalue())
            self.assertNotIn("tokentrim show", out.getvalue())
        finally:
            originals.disable()
        after = set(os.listdir(os.path.join(home, "originals"))) if os.path.isdir(os.path.join(home, "originals")) \
            else set()
        self.assertEqual(before, after)

    def test_refuses_network_bind_without_flag(self):
        self.assertEqual(main(["proxy", "--host", "0.0.0.0", "--port", "0"]), 2)
        self.assertEqual(main(["ui", "--host", "0.0.0.0", "--port", "0", "--no-browser"]), 2)


class _Upstream(BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *a):
        pass

    def do_HEAD(self):
        _Upstream.hits += 1
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        _Upstream.hits += 1
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        data = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Servers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.up = _serve(ThreadingHTTPServer(("127.0.0.1", 0), _Upstream))
        cls.px = _serve(ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
            f"http://127.0.0.1:{cls.up.server_port}", Config.from_level("balanced"))))
        cls.ui = _serve(make_server(0))

    @classmethod
    def tearDownClass(cls):
        for s in (cls.up, cls.px, cls.ui):
            s.shutdown()
            s.server_close()

    def req(self, server, method, path, headers=None, body=b"{}"):
        c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        c.putrequest(method, path, skip_host=True)
        for k, v in (headers or {}).items():
            c.putheader(k, v)
        c.putheader("Content-Length", str(len(body)))
        c.endheaders(body)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_proxy_allows_local(self):
        n = _Upstream.hits
        st, _ = self.req(self.px, "POST", "/v1/messages", {"Host": f"127.0.0.1:{self.px.server_port}"})
        self.assertEqual(st, 200)
        self.assertEqual(_Upstream.hits, n + 1)

    def test_proxy_blocks_rebinding_and_websites(self):
        n = _Upstream.hits
        for h in ({"Host": "attacker.example:8770"},
                  {"Host": "localhost", "Origin": "https://attacker.example"}):
            st, _ = self.req(self.px, "POST", "/v1/messages", h)
            self.assertEqual(st, 403, h)
        st, _ = self.req(self.px, "POST", "http://other.example/v1/messages", {"Host": "localhost"})
        self.assertEqual(st, 403)
        self.assertEqual(_Upstream.hits, n)  # nothing reached the API

    def test_proxy_forwards_head(self):  # Claude Code's connectivity check
        n = _Upstream.hits
        c = http.client.HTTPConnection("127.0.0.1", self.px.server_port, timeout=10)
        c.request("HEAD", "/api/hello")
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        self.assertEqual(r.read(), b"")
        c.request("HEAD", "/api/hello")  # keep-alive still usable after a HEAD
        self.assertEqual(c.getresponse().status, 200)
        c.close()
        self.assertEqual(_Upstream.hits, n + 2)

    def test_change_format(self):
        from tokentrim.proxy import _change
        self.assertEqual(_change(100, 1000), "-100 tokens, -10.0%")
        self.assertEqual(_change(-163, 16095), "+163 tokens, +1.0%")
        self.assertEqual(_change(0, 0), "0 tokens, 0.0%")

    def test_proxy_rejects_huge_or_bad_length(self):
        c = http.client.HTTPConnection("127.0.0.1", self.px.server_port, timeout=10)
        c.putrequest("POST", "/v1/messages")
        c.putheader("Content-Length", str(10 ** 12))
        c.endheaders()
        self.assertEqual(c.getresponse().status, 413)
        c.close()

    def test_ui_blocks_rebinding_and_cross_site_posts(self):
        st, _ = self.req(self.ui, "GET", "/api/stats", {"Host": "attacker.example"})
        self.assertEqual(st, 403)
        st, _ = self.req(self.ui, "POST", "/api/settings",
                         {"Host": "localhost", "Origin": "https://attacker.example",
                          "Content-Type": "application/json"}, b'{"settings": {}}')
        self.assertEqual(st, 403)
        st, _ = self.req(self.ui, "GET", "/api/stats", {"Host": f"localhost:{self.ui.server_port}"})
        self.assertEqual(st, 200)

    def test_ui_security_headers(self):
        c = http.client.HTTPConnection("127.0.0.1", self.ui.server_port, timeout=10)
        c.request("GET", "/api/stats")
        r = c.getresponse()
        r.read()
        self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        c.close()


if __name__ == "__main__":
    unittest.main()
