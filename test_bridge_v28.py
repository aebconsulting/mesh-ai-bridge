"""v28: the channel tapback is per-channel (persisted set, API-controlled).

Reuses the v26 on_receive harness so these assertions cover the toggle only, not a
second copy of the fake radio.
"""
import io
import json
import os
import sqlite3
import tempfile

from test_bridge_v26 import _function, build_ns, pkt

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


def _harness(initial, allowed=(0, 1, 2)):
    path = os.path.join(tempfile.mkdtemp(), "memory.db")

    def db():
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        return c

    common = {"db": db, "json": json, "ALLOWED": set(allowed),
              "tapback_channels": set(initial), "log": lambda *a: None}
    setter, ns = _function("set_tapback_channel", common)
    return path, db, setter, ns


def _stored(db):
    row = db().execute("SELECT value FROM settings WHERE key='tapback_channels'").fetchone()
    return json.loads(row[0]) if row else None


# ------------------------------------------------------------ persistence
def test_round_trip_persists_and_loads():
    _, db, setter, ns = _harness({0})
    assert setter(1, True) == [0, 1]
    assert setter(0, False) == [1]
    assert _stored(db) == [1]
    ns["tapback_channels"] = {0, 2}
    loader, load_ns = _function("load_tapback_channels", ns)
    assert loader() == [1]
    assert load_ns["tapback_channels"] == {1}


def test_always_intersects_allowed():
    _, _, setter, ns = _harness({0, 7})
    assert setter(7, True) == [0]
    assert ns["tapback_channels"] <= ns["ALLOWED"]


def test_load_keeps_default_when_no_row():
    _, _, _, ns = _harness({0, 1})
    loader, load_ns = _function("load_tapback_channels", ns)
    assert loader() == [0, 1]


def test_load_rejects_non_list_and_keeps_default():
    _, db, _, ns = _harness({0})
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('tapback_channels', ?)",
                  (json.dumps(True),))
    loader, load_ns = _function("load_tapback_channels", ns)
    assert loader() == [0], "a corrupt row must not silently change the ack set"


def test_load_rejects_bool_members():
    _, db, _, ns = _harness({0})
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('tapback_channels', ?)",
                  (json.dumps([True, 1]),))
    loader, _ = _function("load_tapback_channels", ns)
    assert loader() == [0]


# ------------------------------------------------- v27 -> v28 migration
def test_legacy_global_true_does_not_enable_any_channel():
    """v29: a v27 global ON must NOT silently claim every channel. Turning a channel on
    is always an explicit act, so the migration lands on nothing and says so."""
    _, db, _, ns = _harness(set(), allowed=(0, 1, 2))
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('tapbacks', ?)", (json.dumps(True),))
    loader, load_ns = _function("load_tapback_channels", ns)
    assert loader() == []
    assert load_ns["tapback_channels"] == set()


def test_legacy_global_false_also_lands_on_none():
    _, db, _, ns = _harness({0, 1}, allowed=(0, 1, 2))
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('tapbacks', ?)", (json.dumps(False),))
    loader, _ = _function("load_tapback_channels", ns)
    assert loader() == []


def test_new_key_wins_over_legacy_key():
    _, db, _, ns = _harness(set(), allowed=(0, 1, 2))
    with db() as c:
        c.execute("INSERT INTO settings(key, value) VALUES('tapbacks', ?)", (json.dumps(True),))
        c.execute("INSERT INTO settings(key, value) VALUES('tapback_channels', ?)",
                  (json.dumps([2]),))
    loader, _ = _function("load_tapback_channels", ns)
    assert loader() == [2], "once migrated, the legacy row must never override again"


# ------------------------------------------------------------- behaviour
def test_tapback_sent_on_an_enabled_channel():
    on_receive, iface, rec, _ = build_ns(tapbacks=True)
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    assert len(rec["tapbacks"]) == 1


def test_no_tapback_on_a_channel_that_is_off():
    """ch0 answers @ai but is not in the ack set -- the DM goes, the tapback does not."""
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), tapback_channels=(1,))
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    assert rec["tapbacks"] == []
    assert len(rec["queued"]) == 1, "the answer is independent of the ack"


def test_tapback_follows_the_channel_it_arrived_on():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0, 2), tapback_channels=(2,))
    on_receive(packet=pkt("@ai hello", ch=2), interface=iface)
    assert [t["channelIndex"] for t in rec["tapbacks"]] == [2]


def test_channel_off_still_dms_the_answer():
    on_receive, iface, rec, _ = build_ns(tapbacks=False)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert rec["tapbacks"] == []
    rec["queued"][0][3]("answer")
    assert iface.dms[0]["destinationId"] == "!deadbeef"
    assert iface.broadcasts == []


def test_channel_off_still_dms_the_radio_check():
    on_receive, iface, rec, _ = build_ns(tapbacks=False, radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping"), interface=iface)
    assert rec["tapbacks"] == []
    assert iface.dms[0]["text"].startswith("ACK")
    assert iface.broadcasts == []


# ----------------------------------------------------------------- wiring
def test_api_surface_is_wired():
    assert 'if self.path == "/api/tapbacks":' in SRC
    assert '"/api/send", "/api/ai_channels", "/api/tapbacks"' in SRC
    assert '"tapback_channels": sorted(tapback_channels),' in SRC
    assert '"tapback_channels": set_tapback_channel(ch, enabled)' in SRC
    assert "load_tapback_channels()" in SRC
    assert "if ch not in tapback_channels or not mesh_id:" in SRC


def test_post_validation_mirrors_ai_channels():
    for guard in ("channel must be an integer", "channel out of range",
                  "enabled must be a boolean", "channel not allowed"):
        assert guard in SRC


def test_env_default_pinned():
    assert '_tb_env = os.environ.get("TAPBACK_CHANNELS", "")' in SRC
