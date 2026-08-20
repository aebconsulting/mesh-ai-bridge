"""v33: the ping/test auto-responder is controlled separately from the @ai bot."""
import io
import json
import os
import sqlite3
import tempfile

from test_bridge_v26 import _function, build_ns, pkt

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


def _harness(initial, allowed=(0, 1, 2, 3)):
    path = os.path.join(tempfile.mkdtemp(), "memory.db")

    def db():
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
        return c

    common = {"db": db, "json": json, "ALLOWED": set(allowed),
              "radio_check_channels": set(initial), "log": lambda *a: None}
    setter, ns = _function("set_radio_check_channel", common)
    return path, db, setter, ns


def test_round_trip_persists_under_its_own_key():
    _, db, setter, ns = _harness({0})
    assert setter(2, True) == [0, 2]
    row = db().execute("SELECT value FROM settings WHERE key='radio_check_channels'").fetchone()
    assert json.loads(row[0]) == [0, 2]
    ns["radio_check_channels"] = set()
    loader, load_ns = _function("load_radio_check_channels", ns)
    assert loader() == [0, 2]


def test_does_not_collide_with_the_ai_channels_key():
    # Two independent settings rows; flipping one must never move the other.
    _, db, setter, _ = _harness({0})
    setter(3, True)
    keys = [r[0] for r in db().execute("SELECT key FROM settings").fetchall()]
    assert "radio_check_channels" in keys
    assert "ai_channels" not in keys


def test_always_intersects_allowed():
    _, _, setter, ns = _harness({0}, allowed=(0, 1))
    assert setter(7, True) == [0]


def test_default_is_empty_opt_in():
    # This is the traffic that cost the broker account; it must never default on.
    assert '_rc_env = os.environ.get("RADIO_CHECK_CHANNELS", "").strip()' in SRC
    assert "RADIO_CHECK_DEFAULT = {int(c) for c in _rc_env.split(\",\") if c.strip() != \"\"} & ALLOWED" in SRC


def test_ping_answers_where_radio_checks_are_on():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check_channels=(0,),
                                         radio_check="ACK,0 hops", has_key=True)
    on_receive(packet=pkt("ping", ch=0), interface=iface)
    assert iface.sent, "a radio check on an enabled channel must answer"


def test_ping_is_silent_where_radio_checks_are_off_even_with_ai_on():
    """The whole point: @ai enabled must NOT drag the status responder along."""
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check_channels=(),
                                         radio_check="ACK,0 hops", has_key=True)
    on_receive(packet=pkt("ping", ch=0), interface=iface)
    assert iface.sent == []
    assert rec["tapbacks"] == []


def test_ai_answers_where_radio_checks_are_off():
    # The converse: killing the responder must not kill the assistant.
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check_channels=(),
                                         has_key=True)
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    assert len(rec["queued"]) == 1


def test_at_ai_ping_is_not_a_back_door():
    """"@ai ping" is still a radio check and obeys the radio-check set."""
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check_channels=(),
                                         radio_check="ACK,0 hops", has_key=True)
    on_receive(packet=pkt("@ai ping", ch=0), interface=iface)
    assert iface.sent == []
    assert rec["queued"] == [], "and it must not fall through to the LLM either"


def test_at_ai_ping_answers_when_radio_checks_are_on():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check_channels=(0,),
                                         radio_check="ACK,0 hops", has_key=True)
    on_receive(packet=pkt("@ai ping", ch=0), interface=iface)
    assert iface.dms[0]["text"].startswith("ACK")


def test_dm_radio_check_ignores_the_channel_set():
    """A DM is not shared airtime; a direct radio check always answers."""
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check_channels=(),
                                         radio_check="ACK,0 hops", has_key=True)
    on_receive(packet=pkt("ping", to=111), interface=iface)
    assert iface.dms[0]["text"].startswith("ACK")


def test_api_surface_is_wired():
    assert 'if self.path == "/api/radio_checks":' in SRC
    assert '"/api/radio_checks"' in SRC
    assert '"radio_check_channels": set_radio_check_channel(ch, enabled)' in SRC
    assert '"radio_check_channels": sorted(radio_check_channels),' in SRC
    assert "load_radio_check_channels()" in SRC
