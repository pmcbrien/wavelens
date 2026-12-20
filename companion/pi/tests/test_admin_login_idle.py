"""Admin page: Enter submits the password forms, and a login ends after SESSION_IDLE without use
(never later than SESSION_TTL after logging in). Invented data only. Standard library (plus node when present):
    python3 -m pytest -q companion/pi/tests/test_admin_login_idle.py
"""
from __future__ import annotations

import contextlib
import http.client
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))


def load_admin():
    argv, sys.argv = sys.argv, ["wavelens_admin"]
    try:
        spec = importlib.util.spec_from_file_location("wavelens_admin_for_login_idle_test",
                                                      os.path.join(HERE, "..", "wavelens_admin.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.argv = argv


A = load_admin()
NODE = shutil.which("node")
PASSWORD = "invented-pass-123"


class SessionTable(unittest.TestCase):
    def test_new_session_lasts_one_idle_period(self):
        s = A.Sessions()
        tok = s.new()
        e = s.get(tok, touch=False)["expires"]
        self.assertAlmostEqual(e, time.time() + A.SESSION_IDLE, delta=5)

    def test_use_slides_the_expiry(self):
        s = A.Sessions()
        tok = s.new()
        s.table[tok]["expires"] = time.time() + 60           # nearly idle
        s.get(tok)
        self.assertAlmostEqual(s.table[tok]["expires"], time.time() + A.SESSION_IDLE, delta=5)

    def test_untouched_lookup_does_not_slide(self):
        s = A.Sessions()
        tok = s.new()
        soon = time.time() + 60
        s.table[tok]["expires"] = soon
        self.assertIsNotNone(s.get(tok, touch=False))
        self.assertEqual(s.table[tok]["expires"], soon)

    def test_idle_session_ends(self):
        s = A.Sessions()
        tok = s.new()
        s.table[tok]["expires"] = time.time() - 1             # 30 minutes passed with no request
        self.assertIsNone(s.get(tok))
        self.assertNotIn(tok, s.table)

    def test_never_past_the_absolute_limit(self):
        s = A.Sessions()
        tok = s.new()
        s.table[tok]["created"] = time.time() - A.SESSION_TTL + 120   # logged in almost 12 h ago
        s.get(tok)
        self.assertLessEqual(s.table[tok]["expires"], s.table[tok]["created"] + A.SESSION_TTL + 0.001)
        s.table[tok]["created"] = time.time() - A.SESSION_TTL - 1      # past 12 h, however busy
        self.assertIsNone(s.get(tok))
        self.assertNotIn(tok, s.table)

    def test_file_keeps_login_time_and_writes_are_throttled(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            s1 = A.Sessions(path)
            tok = s1.new()
            saved = json.load(open(path))[tok]
            self.assertEqual(set(saved), {"created", "expires", "csrf"})
            mtime = os.stat(path).st_mtime_ns
            for _ in range(20):                                # a burst of requests: no rewrite each time
                s1.get(tok)
            self.assertEqual(os.stat(path).st_mtime_ns, mtime)
            s1.table[tok]["expires"] = time.time() + 10        # far from what the file holds
            s1.get(tok)
            again = json.load(open(path))[tok]
            self.assertAlmostEqual(again["expires"], time.time() + A.SESSION_IDLE, delta=5)
            s2 = A.Sessions(path)
            self.assertEqual(s2.get(tok, touch=False)["created"], saved["created"])

    def test_old_file_without_login_time_gets_the_idle_limit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"tok-a": {"expires": time.time() + 11 * 3600, "csrf": "csrf-a"},
                           "tok-b": {"expires": time.time() - 5, "csrf": "csrf-b"}}, f)
            s = A.Sessions(path)
            self.assertEqual(set(s.table), {"tok-a"})
            self.assertLessEqual(s.table["tok-a"]["expires"], time.time() + A.SESSION_IDLE + 1)


class LiveHandler(unittest.TestCase):
    """The real handler on a loopback port, with an invented admin password."""

    def setUp(self):
        self.saved = (A.admin_exists, A.host_ok, A.admin_check_password)
        A.admin_exists = lambda: True
        A.host_ok = lambda h: True
        A.admin_check_password = lambda p: p == PASSWORD
        self.srv = A.ThreadingHTTPServer(("127.0.0.1", 0), A.Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        A.admin_exists, A.host_ok, A.admin_check_password = self.saved

    def ask(self, method, path, body=None, cookie=None, ctype=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=10)
        h = {"Host": f"127.0.0.1:{self.srv.server_address[1]}"}
        if cookie:
            h["Cookie"] = cookie
        if ctype:
            h["Content-Type"] = ctype
        with contextlib.redirect_stderr(io.StringIO()):
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
            data = r.read().decode("utf-8", "replace")
        cookies = r.msg.get_all("Set-Cookie") or []
        c.close()
        return r.status, cookies, data

    @staticmethod
    def max_age(cookies):
        self_ = [c for c in cookies if c.startswith("wl_session=")]
        assert len(self_) == 1, cookies
        return int(re.search(r"Max-Age=(-?\d+)", self_[0]).group(1))

    def login(self):
        st, cookies, _ = self.ask("POST", "/login", urllib.parse.urlencode({"password": PASSWORD}),
                                  ctype="application/x-www-form-urlencoded")
        self.assertEqual(st, 303)
        self.assertEqual(self.max_age(cookies), A.SESSION_IDLE)
        tok = cookies[0].split(";", 1)[0].split("=", 1)[1]
        return tok, f"wl_session={tok}"

    def test_login_page_and_forms_submit_on_enter(self):
        _, _, page = self.ask("GET", "/login")
        self.assertIn('action="/login" data-enter', page)
        self.assertIn(A.ENTER_JS.strip(), page)
        tok, cookie = self.login()
        _, _, acct = self.ask("GET", "/account", cookie=cookie)
        self.assertIn('action="/account" data-enter', acct)
        self.assertIn(A.ENTER_JS.strip(), acct)
        self.assertIn("30 minutes", acct)
        A.admin_exists = lambda: False                         # first run
        _, _, setup = self.ask("GET", "/")
        self.assertIn('action="/" data-enter', setup)
        self.assertIn(A.ENTER_JS.strip(), setup)
        A.SESSIONS.drop(tok)

    def test_wrong_password_sets_no_session(self):
        st, cookies, page = self.ask("POST", "/login", "password=not-it", ctype="application/x-www-form-urlencoded")
        self.assertEqual(st, 200)
        self.assertIn("Wrong password", page)
        self.assertEqual([c for c in cookies if c.startswith("wl_session=")], [])

    def test_each_page_renews_the_cookie_and_polls_do_not(self):
        tok, cookie = self.login()
        A.SESSIONS.table[tok]["expires"] = time.time() + 100
        st, cookies, _ = self.ask("GET", "/api/no-such-poll", cookie=cookie)
        self.assertLessEqual(self.max_age(cookies), 100)       # cookie says what's left, unchanged
        self.assertAlmostEqual(A.SESSIONS.table[tok]["expires"], time.time() + 100, delta=5)
        st, cookies, _ = self.ask("GET", "/account", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertGreater(self.max_age(cookies), A.SESSION_IDLE - 10)
        self.assertAlmostEqual(A.SESSIONS.table[tok]["expires"], time.time() + A.SESSION_IDLE, delta=5)
        A.SESSIONS.drop(tok)

    def test_idle_session_gets_the_login_page(self):
        tok, cookie = self.login()
        A.SESSIONS.table[tok]["expires"] = time.time() - 1
        st, cookies, page = self.ask("GET", "/account", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertIn('action="/login"', page)
        self.assertNotIn("Change password", page)
        self.assertEqual([c for c in cookies if c.startswith("wl_session=")], [])

    def test_logout_sends_only_the_expired_cookie(self):
        tok, cookie = self.login()
        csrf = A.SESSIONS.get(tok)["csrf"]
        st, cookies, _ = self.ask("POST", "/logout", urllib.parse.urlencode({"csrf": csrf}), cookie=cookie,
                                  ctype="application/x-www-form-urlencoded")
        self.assertEqual(st, 303)
        self.assertEqual(self.max_age(cookies), 0)
        self.assertIsNone(A.SESSIONS.get(tok))


ENTER_HARNESS = r"""
// A minimal DOM: one form with one password box. mode "native": the browser submits on Enter itself;
// "swallowed": something (a saved-login pop-up) eats the Enter key, so only the script can submit.
const mode = process.argv[2], key = process.argv[3];
const out = {requestSubmit: 0};
function target(){ const l = {}; return {l, addEventListener(t, f){ (l[t] = l[t] || []).push(f); },
  fire(t, e){ (l[t] || []).forEach(f => f(e)); }}; }
const pw = target(), form = target(), btn = {click(){ out.click = (out.click || 0) + 1; }};
form.querySelectorAll = () => [pw];
form.querySelector = () => btn;
form.requestSubmit = () => { out.requestSubmit++; form.fire('submit', {}); };
global.document = {querySelectorAll: sel => sel === 'form[data-enter]' ? [form] : []};
eval(require('fs').readFileSync(process.argv[4], 'utf8'));
pw.fire('keydown', {key, keyCode: key === 'Enter' ? 13 : 65, isComposing: false});
if (mode === 'native' && key === 'Enter') form.fire('submit', {});
setTimeout(() => process.stdout.write(JSON.stringify(out)), 20);
"""


@unittest.skipUnless(NODE, "node is not installed")
class EnterScript(unittest.TestCase):
    def run_js(self, mode, key):
        body = A.ENTER_JS.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        with tempfile.TemporaryDirectory() as d:
            js, h = os.path.join(d, "enter.js"), os.path.join(d, "harness.js")
            open(js, "w").write(body)
            open(h, "w").write(ENTER_HARNESS)
            r = subprocess.run([NODE, h, mode, key, js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_enter_submits_when_the_browser_did_not(self):
        self.assertEqual(self.run_js("swallowed", "Enter")["requestSubmit"], 1)

    def test_no_second_submit_when_the_browser_already_did(self):
        self.assertEqual(self.run_js("native", "Enter")["requestSubmit"], 0)

    def test_other_keys_do_nothing(self):
        self.assertEqual(self.run_js("swallowed", "a")["requestSubmit"], 0)


if __name__ == "__main__":
    unittest.main()
