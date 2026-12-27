"""Counterexample tests for lawson_wifi (desk only)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))
from sunnypilot.falconpilot import lawson_wifi as lw

CONSENT_HTML = """
<html><body>
<form action="/agree" method="post">
  <input type="hidden" name="token" value="abc123">
  <input type="checkbox" name="agree">
  <input type="submit" name="connect" value="インターネットに接続する">
</form>
</body></html>
"""

EMAIL_HTML = """
<html><body>
<form action="/register" method="post">
  <input type="email" name="email">
  <input type="checkbox" name="agree">
  <input type="submit" value="登録">
</form>
</body></html>
"""


def test_profile_never_autoconnects_and_mac_is_permanent():
  cmd = lw.profile_add_cmd()
  joined = " ".join(cmd)
  assert "connection.autoconnect no" in joined
  assert "cloned-mac-address permanent" in joined
  assert "mac-address-randomization 1" in joined
  assert "connection.metered yes" in joined
  assert lw.SSID in cmd


def test_never_steals_an_active_network():
  assert lw.should_connect("HomeWiFi", 90) is False
  assert lw.should_connect("iPhone", 90) is False
  assert lw.should_connect(lw.SSID, 90) is False


def test_weak_or_absent_lawson_does_not_connect():
  assert lw.should_connect(None, None) is False
  assert lw.should_connect(None, lw.MIN_SIGNAL - 1) is False
  assert lw.should_connect(None, lw.MIN_SIGNAL) is True


def test_unknown_portal_host_submits_nothing():
  forms = lw.parse_forms(CONSENT_HTML)
  assert lw.portal_decision("https://evil.example/agree", forms, {"portal.docomo.example"}) is None
  assert lw.portal_decision("https://portal.docomo.example/agree", forms, set()) is None


def test_allowlisted_consent_form_is_submitted_with_checkbox_on():
  forms = lw.parse_forms(CONSENT_HTML)
  form = lw.portal_decision("https://portal.docomo.example/start", forms, {"portal.docomo.example"})
  assert form is not None
  assert form.fields["token"] == "abc123"
  assert form.fields["agree"] == "on"


def test_email_request_always_aborts():
  forms = lw.parse_forms(EMAIL_HTML)
  assert forms[0].has_email_field
  assert lw.portal_decision("https://portal.docomo.example/register", forms, {"portal.docomo.example"}) is None


def test_daily_budget_resets_by_date():
  assert lw.passes_today({"date": "2026-12-27", "passes": 5}, "2026-12-27") == 5
  assert lw.passes_today({"date": "2026-12-26", "passes": 5}, "2026-12-27") == 0
  assert lw.passes_today({}, "2026-12-27") == 0


def test_enabled_defaults_off_and_file_enables(tmp_path=None):
  import tempfile
  assert lw.enabled() is False  # no file, no param on desk
  with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "enabled")
    open(f, "w").close()
    old = lw.ENABLED_FILE
    lw.ENABLED_FILE = f
    try:
      assert lw.enabled() is True
    finally:
      lw.ENABLED_FILE = old


def test_profile_contents_are_verified_not_just_name():
  good = dict(lw.PROFILE_EXPECTED)
  assert lw.profile_mismatches(good) == []
  for key, bad_value in [("connection.autoconnect", "yes"),
                         ("802-11-wireless.ssid", "EvilTwin"),
                         ("connection.metered", "no"),
                         ("802-11-wireless.cloned-mac-address", "random"),
                         ("802-11-wireless.mac-address-randomization", "2")]:
    tampered = dict(good, **{key: bad_value})
    assert lw.profile_mismatches(tampered) == [key]
  assert lw.profile_mismatches({}) != []  # unreadable profile is not trusted


def test_dead_or_home_visible_lawson_is_released():
  assert lw.should_release_lawson(0, {"HomeWiFi"}, {"HomeWiFi"}) is True
  assert lw.should_release_lawson(lw.MAX_CONSECUTIVE_FAILURES, set(), set()) is True
  assert lw.should_release_lawson(1, {lw.SSID}, {"HomeWiFi"}) is False
  assert lw.should_release_lawson(0, {"Neighbour"}, {"HomeWiFi"}) is False


def test_app_toggle_off_beats_enabled_file():
  import tempfile
  with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "enabled")
    open(f, "w").close()
    old_file, old_params = lw.ENABLED_FILE, lw._params
    lw.ENABLED_FILE = f
    try:
      class FakeParams:
        def __init__(self, value):
          self._value = value
        def get(self, key, return_default=False):
          return self._value
        def get_bool(self, key):
          return self._value is True
      # Explicit OFF in the app must win over the enabled file.
      lw._params = FakeParams(False)
      assert lw.enabled() is False
      lw._params = FakeParams(True)
      assert lw.enabled() is True
    finally:
      lw.ENABLED_FILE, lw._params = old_file, old_params


def test_fetch_refuses_redirect_to_non_allowlisted_host():
  import threading
  from http.server import BaseHTTPRequestHandler, HTTPServer

  class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
      if self.path == "/start":
        self.send_response(302)
        self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
        self.end_headers()
      elif self.path == "/ok":
        self.send_response(302)
        self.send_header("Location", "/consent")
        self.end_headers()
      else:
        body = b"<html>consent</html>"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
      pass

  server = HTTPServer(("127.0.0.1", 0), Handler)
  threading.Thread(target=server.serve_forever, daemon=True).start()
  try:
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
      lw.fetch(base + "/start", {"127.0.0.1"})
      raise AssertionError("redirect to non-allowlisted host was followed")
    except OSError:
      pass
    final_url, html = lw.fetch(base + "/ok", {"127.0.0.1"})
    assert final_url.endswith("/consent") and "consent" in html
  finally:
    server.shutdown()
