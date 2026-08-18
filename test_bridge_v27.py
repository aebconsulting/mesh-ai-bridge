"""v27: the channel tapback is a runtime toggle (persisted, API-controlled).

Reuses the v26 on_receive harness so the behavioural assertions here are about the
toggle only, not a second copy of the fake radio.
"""
import ast
import io
import json
import os
import sqlite3
import tempfile

from test_bridge_v26 import _function, build_ns, pkt

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


def _settings_harness(initial):
    path = os.path.join(tempfile.mkdtemp(), "memory.db")

    def db():
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        return c

    common = {"db": db, "json": json, "tapbacks_enabled": initial, "log": lambda *a: None}
    setter, ns = _function("set_tapbacks", common)
    return path, db, setter, ns


def test_set_tapbacks_round_trip_persists_and_loads():
    path, db, setter, ns = _settings_harness(True)
    assert setter(False) is False
    loader, load_ns = _function("load_tapbacks", ns)
    assert loader() is False
    assert load_ns["tapbacks_enabled"] is False
    assert json.loads(db().execute(
        "SELECT value FROM settings WHERE key='tapbacks'").fetchone()[0]) is False


def test_set_tapbacks_coerces_to_bool():
    _, db, setter, _ = _settings_harness(False)
    assert setter(1) is True
    stored = json.loads(db().execute(
        "SELECT value FROM settings WHERE key='tapbacks'").fetchone()[0])
    assert stored is True and isinstance(stored, bool)


def test_load_tapbacks_keeps_default_when_no_row():
    _, _, _, ns = _settings_harness(True)
    loader, load_ns = _function("load_tapbacks", ns)
    assert loader() is True


def test_load_tapbacks_rejects_non_boolean_and_keeps_default():
    path, db, setter, ns = _settings_harness(True)
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('tapbacks', ?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps([0, 1]),))
    loader, load_ns = _function("load_tapbacks", ns)
    assert loader() is True, "a corrupt row must not silently disable the ack"


def test_toggle_off_suppresses_the_tapback():
    on_receive, iface, rec, _ = build_ns(tapbacks=False)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert rec["tapbacks"] == []


def test_toggle_off_still_answers_by_dm():
    """The toggle governs the public receipt only -- never the answer itself."""
    on_receive, iface, rec, _ = build_ns(tapbacks=False)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert len(rec["queued"]) == 1
    rec["queued"][0][3]("answer")
    assert iface.dms[0]["destinationId"] == "!deadbeef"
    assert iface.broadcasts == []


def test_toggle_off_still_dms_the_radio_check():
    on_receive, iface, rec, _ = build_ns(tapbacks=False, radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping"), interface=iface)
    assert rec["tapbacks"] == []
    assert iface.dms[0]["text"].startswith("ACK")
    assert iface.broadcasts == []


def test_toggle_on_is_the_default_path():
    on_receive, iface, rec, _ = build_ns(tapbacks=True)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert len(rec["tapbacks"]) == 1


def test_api_surface_is_wired():
    assert 'if self.path == "/api/tapbacks":' in SRC
    assert '"/api/send", "/api/ai_channels", "/api/tapbacks"' in SRC
    assert '"tapbacks": tapbacks_enabled,' in SRC          # /api/health
    assert '"tapbacks": set_tapbacks(enabled)' in SRC       # POST
    assert 'enabled must be a boolean' in SRC
    assert "load_tapbacks()" in SRC                         # called at startup


def test_env_default_pinned():
    assert ('TAPBACKS_DEFAULT = os.environ.get("CHANNEL_ACK_TAPBACK", "1")'
            '.lower() in ("1", "true", "yes")') in SRC
