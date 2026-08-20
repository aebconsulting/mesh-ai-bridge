"""v30: a PKI-refused DM reply is re-sent on the channel the question came from.

Radio-free: functions are ast-extracted from bridge.py and driven against fakes.
"""
import io
import os
import threading
import time

from test_bridge_v26 import _function, build_ns, pkt

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


def _reg_ns(enabled=True, ttl=300.0, cap=256, pending=None):
    ns = {"time": time, "threading": threading, "log": lambda *a: None,
          "FALLBACK_ON_PKI": enabled, "FALLBACK_TTL_S": ttl, "FALLBACK_MAX": cap,
          "_fallback_pending": pending if pending is not None else {},
          "_fallback_lock": threading.Lock()}
    fn, ns = _function("register_channel_fallback", ns)
    return fn, ns


def _fb_ns(pending, ai_channels=(0,)):
    sent = []

    def fake_send_and_log(send_fn, nid, nname, ch, is_dm, is_ai, text, **kw):
        sent.append({"node_id": nid, "ch": ch, "is_dm": is_dm, "text": text,
                     "reply_to_id": kw.get("reply_to_id")})
        return send_fn()

    ns = {"time": time, "threading": threading, "log": lambda *a: None,
          "_fallback_pending": pending, "_fallback_lock": threading.Lock(),
          "ai_channels": set(ai_channels), "pki_fallbacks": 0,
          "schedule_radio_check_send": lambda fn, **k: fn(),
          "_send_and_log": fake_send_and_log}
    fn, ns = _function("channel_fallback", ns)
    return fn, ns, sent


class Iface(object):
    def __init__(self):
        self.sent = []

    def sendText(self, text, destinationId=None, channelIndex=None, wantAck=False, replyId=None):
        self.sent.append({"text": text, "destinationId": destinationId,
                          "channelIndex": channelIndex, "replyId": replyId})
        return {"id": 1}


def item():
    return {"ch": 2, "text": "ACK,2 hops", "node_id": "!cw", "node_name": "CWP3Mesh",
            "reply_to_id": 555, "ts": time.time()}


def test_registers_a_send():
    reg, ns = _reg_ns()
    reg(777, 2, "hi", "!cw", "CWP3Mesh", 555)
    assert ns["_fallback_pending"][777]["ch"] == 2
    assert ns["_fallback_pending"][777]["text"] == "hi"


def test_ignores_missing_packet_id():
    # A send with no id can never be correlated, so remembering it only leaks.
    reg, ns = _reg_ns()
    reg(None, 2, "hi", "!cw", "CWP3Mesh", 555)
    assert ns["_fallback_pending"] == {}


def test_disabled_registers_nothing():
    reg, ns = _reg_ns(enabled=False)
    reg(777, 2, "hi", "!cw", "CWP3Mesh", 555)
    assert ns["_fallback_pending"] == {}


def test_prunes_expired_entries():
    stale = {1: dict(item(), ts=time.time() - 9999)}
    reg, ns = _reg_ns(pending=stale)
    reg(777, 2, "hi", "!cw", "CWP3Mesh", 555)
    assert 1 not in ns["_fallback_pending"]
    assert 777 in ns["_fallback_pending"]


def test_is_bounded_and_drops_the_oldest():
    full = {i: dict(item(), ts=time.time() + i) for i in range(4)}
    reg, ns = _reg_ns(cap=4, pending=full)
    reg(777, 2, "hi", "!cw", "CWP3Mesh", 555)
    assert len(ns["_fallback_pending"]) <= 4
    assert 777 in ns["_fallback_pending"]
    assert 0 not in ns["_fallback_pending"]


def test_resends_on_the_originating_channel():
    fb, ns, sent = _fb_ns({777: item()}, ai_channels=(2,))
    iface = Iface()
    fb(777, iface, "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert len(iface.sent) == 1
    assert iface.sent[0]["channelIndex"] == 2
    assert iface.sent[0]["destinationId"] is None
    assert iface.sent[0]["text"] == "ACK,2 hops"
    assert iface.sent[0]["replyId"] == 555


def test_resend_is_logged_as_a_broadcast():
    fb, ns, sent = _fb_ns({777: item()}, ai_channels=(2,))
    fb(777, Iface(), "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert sent[0]["is_dm"] is False
    assert sent[0]["ch"] == 2


def test_falls_back_at_most_once():
    pending = {777: item()}
    fb, ns, sent = _fb_ns(pending, ai_channels=(2,))
    iface = Iface()
    fb(777, iface, "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    fb(777, iface, "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert len(iface.sent) == 1
    assert pending == {}


def test_unknown_id_is_a_noop():
    fb, ns, sent = _fb_ns({}, ai_channels=(2,))
    iface = Iface()
    fb(999, iface, "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert iface.sent == []


def test_skips_when_channel_no_longer_answers():
    fb, ns, sent = _fb_ns({777: item()}, ai_channels=(0,))
    iface = Iface()
    fb(777, iface, "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert iface.sent == []


def test_counts_successful_fallbacks():
    fb, ns, sent = _fb_ns({777: item()}, ai_channels=(2,))
    fb(777, Iface(), "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert ns["pki_fallbacks"] == 1


def test_send_failure_never_escapes():
    class Boom(object):
        def sendText(self, *a, **k):
            raise RuntimeError("radio busy")
    fb, ns, sent = _fb_ns({777: item()}, ai_channels=(2,))
    fb(777, Boom(), "failed:PKI_SEND_FAIL_PUBLIC_KEY")
    assert ns["pki_fallbacks"] == 0


def test_channel_query_reply_is_registered():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,))
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    rec["queued"][0][3]("answer")
    assert [f["ch"] for f in rec["fallbacks"]] == [0]
    assert rec["fallbacks"][0]["text"] == "answer"


def test_channel_radio_check_is_registered():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping", ch=0), interface=iface)
    assert len(rec["fallbacks"]) == 1
    assert rec["fallbacks"][0]["text"] == "ACK,0 hops"


def test_dm_reply_is_not_registered():
    # A real DM has nowhere to fall back to, and must never become a broadcast.
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai hello", to=111), interface=iface)
    rec["queued"][0][3]("answer")
    assert rec["fallbacks"] == []


def test_dm_radio_check_is_not_registered():
    on_receive, iface, rec, _ = build_ns(radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping", to=111), interface=iface)
    assert rec["fallbacks"] == []


def test_trigger_fires_after_the_row_is_recorded():
    i_update = SRC.index("UPDATE msg_log SET ack_state=? WHERE id=?")
    i_trigger = SRC.index('if state.startswith("failed:PKI"):')
    assert i_update < i_trigger, "the failure must be recorded before we react to it"
    assert "channel_fallback(req, interface, state)" in SRC


def test_fallback_send_is_not_itself_registered():
    # Otherwise a broadcast could re-arm the loop.
    body = SRC[SRC.index("def channel_fallback"):SRC.index("def on_receive")]
    assert "register_channel_fallback" not in body


def test_kill_switch_pinned():
    # v32: opt-IN now - a channel response must never be the default
    assert 'FALLBACK_ON_PKI = os.environ.get("FALLBACK_ON_PKI", "0")' in SRC
