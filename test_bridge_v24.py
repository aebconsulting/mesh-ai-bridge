"""v24 per-channel bot controls; radio-free source tests."""
import ast
import io
import json
import os
import sqlite3
import tempfile
from http.server import BaseHTTPRequestHandler

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()
TREE = ast.parse(SRC)


def _function(name, extra=None):
    node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = dict(extra or {})
    exec(compile(ast.Module(body=[node], type_ignores=[]), BRIDGE, "exec"), ns)
    return ns[name], ns


def _env_values(allowed, ai_value):
    old_allowed = os.environ.get("ALLOWED_CHANNELS")
    old_ai = os.environ.get("AI_CHANNELS")
    try:
        os.environ["ALLOWED_CHANNELS"] = allowed
        if ai_value is None:
            os.environ.pop("AI_CHANNELS", None)
        else:
            os.environ["AI_CHANNELS"] = ai_value
        nodes = []
        for n in TREE.body:
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") in
                    ("ALLOWED", "_ai_env", "AI_DEFAULT", "ai_channels") for t in n.targets):
                nodes.append(n)
        ns = {"os": os}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), BRIDGE, "exec"), ns)
        return ns["ALLOWED"], ns["AI_DEFAULT"], ns["ai_channels"]
    finally:
        if old_allowed is None:
            os.environ.pop("ALLOWED_CHANNELS", None)
        else:
            os.environ["ALLOWED_CHANNELS"] = old_allowed
        if old_ai is None:
            os.environ.pop("AI_CHANNELS", None)
        else:
            os.environ["AI_CHANNELS"] = old_ai


def test_env_default_and_parse():
    # v29: unset AI_CHANNELS enables NOTHING. Channels are opt-in, and this same default
    # is the fallback when the settings read fails - so the failure mode is silence.
    assert _env_values("0,1,2", None)[1] == set()
    assert _env_values("0,1,2", "0")[1] == {0}
    assert _env_values("0,1,2", "0,, 2,7,")[1] == {0, 2}


def _settings_harness(initial):
    path = os.path.join(tempfile.mkdtemp(), "memory.db")
    def db():
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        return c
    common = {"db": db, "json": json, "ALLOWED": {0, 1, 2},
              "ai_channels": set(initial), "log": lambda *args: None}
    setter, ns = _function("set_ai_channel", common)
    return path, db, setter, ns


def test_set_ai_channel_round_trip_persists_and_loads():
    path, db, setter, ns = _settings_harness({0})
    assert setter(1, True) == [0, 1]
    assert setter(0, False) == [1]
    ns["ai_channels"] = {0, 2}
    loader, load_ns = _function("load_ai_channels", ns)
    assert loader() == [1]
    assert load_ns["ai_channels"] == {1}
    assert json.loads(db().execute(
        "SELECT value FROM settings WHERE key='ai_channels'").fetchone()[0]) == [1]


def test_set_ai_channel_always_intersects_allowed():
    _, _, setter, ns = _settings_harness({0, 7})
    assert setter(7, True) == [0]
    assert ns["ai_channels"] <= ns["ALLOWED"]


def _handler_harness(token="secret"):
    node = next(n for n in TREE.body if isinstance(n, ast.ClassDef) and n.name == "SendHandler")
    replies = []
    ns = {"BaseHTTPRequestHandler": BaseHTTPRequestHandler, "json": json,
          "hmac": __import__("hmac"), "SEND_TOKEN": token, "ALLOWED": {0},
          "ai_channels": {0}, "set_ai_channel": lambda ch, enabled: [0] if enabled else [],
          "log": lambda *args: None}
    exec(compile(ast.Module(body=[node], type_ignores=[]), BRIDGE, "exec"), ns)
    h = object.__new__(ns["SendHandler"])
    h.path = "/api/ai_channels"
    h._reply = lambda code, obj: replies.append((code, obj))
    return h, replies


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(key, default)


def _post(body, token="secret", configured_token="secret"):
    h, replies = _handler_harness(configured_token)
    raw = json.dumps(body).encode()
    h.headers = _Headers({"Content-Length": str(len(raw)), "X-Send-Token": token})
    h.rfile = io.BytesIO(raw)
    h.do_POST()
    return replies[-1]


def test_endpoint_validation_and_auth():
    assert _post({"channel": True, "enabled": True})[1]["error"] == "channel must be an integer"
    assert _post({"channel": 8, "enabled": True})[1]["error"] == "channel out of range"
    assert _post({"channel": 0})[1]["error"] == "enabled must be a boolean"
    assert _post({"channel": 1, "enabled": True})[1]["error"] == "channel not allowed"
    assert _post({"channel": 0, "enabled": True}, token="")[0] == 401
    assert _post({"channel": 0, "enabled": True}, token="bad")[0] == 401


def test_endpoint_body_must_be_object_and_get_is_public():
    assert _post([])[1]["error"] == "body must be a JSON object"
    h, replies = _handler_harness()
    h.do_GET()
    assert replies[-1] == (200, {"ai_channels": [0], "allowed_channels": [0]})


def test_channel_gates_are_per_service_and_dm_paths_remain_ungated():
    # v33 split the single gate in two: @ai answers follow ai_channels, ping/test
    # follows radio_check_channels. Enabling one must not enable the other.
    assert "RADIO_CHECK_CHANNEL and ch in radio_check_channels" in SRC
    assert "if ch not in ai_channels:" in SRC
    assert "if not is_dm and ch not in radio_check_channels:" in SRC   # "@ai ping"
    assert "ch in ai_channels" not in SRC.replace("if ch not in ai_channels:", ""),         "no remaining path may gate a radio check on the @ai set"
    on_receive = ast.get_source_segment(SRC, next(
        n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == "on_receive"))
    assert "if is_dm:" in on_receive
    assert on_receive.index("if is_dm:") < on_receive.index("if ch not in ai_channels:")
    assert "ch not in ALLOWED" not in on_receive


def test_health_and_banner_expose_v33_state():
    assert '"ai_channels": sorted(ai_channels)' in SRC
    assert '"allowed_channels": sorted(ALLOWED)' in SRC
    assert 'mesh-ai-bridge v33 starting' in SRC
    assert "channels={} ai={} ping={} tapbacks={} db={}" in SRC   # v27 extended the banner
