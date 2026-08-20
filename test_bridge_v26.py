"""v26: channel queries are answered by DM, the channel gets only a tapback.

Radio-free: every function under test is ast-extracted from bridge.py and run
against fakes, so the suite never opens a serial port or a TCP interface.
"""
import ast
import io
import os

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()
TREE = ast.parse(SRC)


def _function(name, extra=None):
    node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = dict(extra or {})
    exec(compile(ast.Module(body=[node], type_ignores=[]), BRIDGE, "exec"), ns)
    return ns[name], ns


class FakeIface(object):
    """Records every TX the bridge attempts, in order."""

    def __init__(self, nodes=None):
        self.nodes = nodes or {}
        self.sent = []
        self.packets = []
        self._pid = 1000

    def sendText(self, text, destinationId=None, channelIndex=None, wantAck=False, replyId=None):
        self.sent.append({"text": text, "destinationId": destinationId,
                          "channelIndex": channelIndex, "wantAck": wantAck, "replyId": replyId})
        return {"id": 1}

    def _generatePacketId(self):
        self._pid += 1
        return self._pid

    def _sendPacket(self, pkt, destinationId=None, wantAck=False):
        self.packets.append({"destinationId": destinationId, "wantAck": wantAck})
        return {"id": 1}

    @property
    def dms(self):
        return [s for s in self.sent if s["destinationId"] is not None]

    @property
    def broadcasts(self):
        return [s for s in self.sent if s["destinationId"] is None]


def build_ns(channel_reply_dm=True, skip_bots=True, ai_channels=(0,),
             duplicate=False, rate_ok=True, radio_check=None, nodes=None,
             tapbacks=True, tapback_channels=None, has_key=True,
             radio_check_channels=None):
    """Namespace for on_receive with every collaborator faked and recorded."""
    iface = FakeIface(nodes)
    rec = {"logged": [], "sent_and_logged": [], "queued": [], "tapbacks": [],
           "fallbacks": []}

    def _send_and_log(send_fn, node_id, node_name, ch, is_dm, is_ai, text,
                      reply_to_id=None, is_reaction=None):
        rec["sent_and_logged"].append({"node_id": node_id, "ch": ch, "is_dm": is_dm,
                                       "text": text, "reply_to_id": reply_to_id,
                                       "is_reaction": is_reaction})
        return send_fn()

    def log_traffic(direction, node_id, node_name, ch, is_dm, is_ai, text, **kw):
        rec["logged"].append({"direction": direction, "node_id": node_id, "ch": ch,
                              "is_dm": is_dm, "is_ai": is_ai, "text": text})

    class FakeQ(object):
        def put(self, item, timeout=None):
            rec["queued"].append(item)

        def qsize(self):
            return 0

    def _send_tapback(interface, text, reply_id, destinationId=None, channelIndex=0):
        rec["tapbacks"].append({"text": text, "reply_id": reply_id,
                                "destinationId": destinationId, "channelIndex": channelIndex})
        return {"id": 7}

    def schedule_radio_check_send(send_fn, delay_s=None, timer_factory=None):
        send_fn()
        return None

    make_quoted_send, _ = _function("make_quoted_send")
    is_bot_name, _ = _function("is_bot_name")

    ns = {
        "os": os, "time": __import__("time"), "threading": __import__("threading"),
        "my_num": 111, "PREFIX": "@ai",
        "node_display": lambda i, nid: (nodes or {}).get(nid, {}).get("name", nid),
        "_inbound_meta": lambda p, d: (p.get("id"), None, 0),
        "log_traffic": log_traffic, "log": lambda m: None,
        "SKIP_BOT_SENDERS": skip_bots, "is_bot_name": is_bot_name,
        "CHANNEL_REPLY_DM": channel_reply_dm,
        # v28: the gate is a per-channel set. tapback_channels pins it exactly;
        # the tapbacks bool is the readable shorthand for all-on / all-off.
        "tapback_channels": (set(tapback_channels) if tapback_channels is not None
                             else (set(ai_channels) if tapbacks else set())), "CHANNEL_ACK_EMOJI": u"\U0001F44D",
        "radio_check_reply": lambda *a, **k: radio_check,
        "live_online_count": lambda *a, **k: 5,
        "_is_duplicate": lambda pid: duplicate,
        "schedule_radio_check_send": schedule_radio_check_send,
        "_send_and_log": _send_and_log, "_send_tapback": _send_tapback,
        "RADIO_CHECK_CHANNEL": True, "RADIO_CHECK_COOLDOWN_S": 120,
        "radio_check_allowed": lambda *a, **k: True, "_rc_last": {},
        "ai_channels": set(ai_channels),
        # v33: ping/test has its own set; defaults to the @ai set so pre-v33 cases read
        # unchanged, and pass radio_check_channels=() to prove the two are independent.
        "radio_check_channels": (set(radio_check_channels)
                                 if radio_check_channels is not None else set(ai_channels)),
        "make_quoted_send": make_quoted_send,
        "allowed_now": lambda s: rate_ok,
        "work_q": FakeQ(), "_queue": __import__("queue"),
        # v30: records which sends were registered for the PKI channel fallback
        # v31: can_dm is faked here; the real one is unit-tested in test_bridge_v31
        "PREFLIGHT_PKI": True, "preflight_channel": 0,
        "can_dm": lambda i, nid: has_key,
        "register_channel_fallback": lambda mid, ch, text, nid, nname, rid: rec["fallbacks"].append(
            {"mesh_id": mid, "ch": ch, "text": text, "node_id": nid, "reply_to_id": rid}),
    }
    ack_fn, _ = _function("channel_ack_tapback", ns)
    ns["channel_ack_tapback"] = ack_fn
    on_receive, _ = _function("on_receive", ns)
    return on_receive, iface, rec, ns


def pkt(text, ch=0, to=999, frm=222, pid=555):
    return {"decoded": {"portnum": "TEXT_MESSAGE_APP", "text": text},
            "from": frm, "to": to, "channel": ch, "id": pid, "fromId": "!deadbeef"}


def test_is_bot_name_matches_advertised_automation():
    is_bot_name, _ = _function("is_bot_name")
    for name in ("MeshBot", "FL-BOT", "weatherbot", "RAZOREDG Base bot", "bot"):
        assert is_bot_name(name) is True, name


def test_is_bot_name_ignores_plain_nodes_and_missing_names():
    is_bot_name, _ = _function("is_bot_name")
    for name in ("RAZOREDG Base", "TRON", "!deadbeef", "", None):
        assert is_bot_name(name) is False, name


def test_channel_query_answers_by_dm_not_broadcast():
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai what is my snr"), interface=iface)
    assert len(rec["queued"]) == 1
    sender, ch, query, send, is_dm = rec["queued"][0]
    send("answer")
    assert iface.broadcasts == [], "the answer must never hit the channel"
    assert [s["destinationId"] for s in iface.dms] == ["!deadbeef"]


def test_channel_query_keeps_lean_chunk_budget():
    # Transport becomes a DM, but the queue item stays is_dm=False so the reply
    # stays on the leaner MAX_CHUNKS budget (keep replies concise and pertinent).
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert rec["queued"][0][4] is False


def test_channel_answer_logged_as_dm_for_ack_semantics():
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai hello"), interface=iface)
    rec["queued"][0][3]("answer")
    answer = [r for r in rec["sent_and_logged"] if r["text"] == "answer"]
    assert len(answer) == 1
    assert answer[0]["is_dm"] is True


def test_channel_query_draws_exactly_one_tapback_on_the_channel():
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    assert len(rec["tapbacks"]) == 1
    tb = rec["tapbacks"][0]
    assert tb["channelIndex"] == 0
    assert tb["destinationId"] is None
    assert tb["reply_id"] == 555
    assert rec["sent_and_logged"][0]["is_reaction"] == 1


def test_one_tapback_per_accepted_query():
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai hello"), interface=iface)
    on_receive(packet=pkt("@ai hello again", pid=556), interface=iface)
    assert len(rec["tapbacks"]) == 2


def test_duplicate_retransmit_draws_no_tapback():
    on_receive, iface, rec, _ = build_ns(duplicate=True)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert rec["tapbacks"] == [] and rec["queued"] == []


def test_rate_limited_sender_draws_no_tapback():
    on_receive, iface, rec, _ = build_ns(rate_ok=False)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert rec["tapbacks"] == [] and rec["queued"] == []


def test_channel_with_bots_disabled_is_silent():
    on_receive, iface, rec, _ = build_ns(ai_channels=(1,))
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    assert rec["tapbacks"] == [] and rec["queued"] == [] and iface.sent == []


def test_channel_message_from_a_bot_is_logged_but_never_answered():
    nodes = {"!deadbeef": {"name": "WeatherBot"}}
    on_receive, iface, rec, _ = build_ns(nodes=nodes)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert len(rec["logged"]) == 1
    assert rec["queued"] == [] and rec["tapbacks"] == [] and iface.sent == []


def test_dm_from_a_bot_is_still_answered():
    # The noise rule is about shared airtime; a direct message is not broadcast.
    nodes = {"!deadbeef": {"name": "WeatherBot"}}
    on_receive, iface, rec, _ = build_ns(nodes=nodes)
    on_receive(packet=pkt("@ai hello", to=111), interface=iface)
    assert len(rec["queued"]) == 1


def test_bot_skip_can_be_disabled():
    nodes = {"!deadbeef": {"name": "WeatherBot"}}
    on_receive, iface, rec, _ = build_ns(nodes=nodes, skip_bots=False)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert len(rec["queued"]) == 1


def test_dm_query_is_unchanged_and_draws_no_tapback():
    on_receive, iface, rec, _ = build_ns()
    on_receive(packet=pkt("@ai hello", to=111), interface=iface)
    assert rec["tapbacks"] == []
    sender, ch, query, send, is_dm = rec["queued"][0]
    assert is_dm is True
    send("answer")
    assert iface.dms[0]["destinationId"] == "!deadbeef"


def test_bare_ping_on_channel_tapbacks_publicly_and_acks_by_dm():
    on_receive, iface, rec, _ = build_ns(radio_check="ACK,0 hops,8.25 dB")
    on_receive(packet=pkt("ping"), interface=iface)
    assert len(rec["tapbacks"]) == 1
    assert iface.broadcasts == []
    assert iface.dms[0]["destinationId"] == "!deadbeef"
    assert iface.dms[0]["text"].startswith("ACK")


def test_bare_ping_by_dm_is_unchanged():
    on_receive, iface, rec, _ = build_ns(radio_check="ACK,0 hops,8.25 dB")
    on_receive(packet=pkt("ping", to=111), interface=iface)
    assert rec["tapbacks"] == []
    assert iface.dms[0]["destinationId"] == "!deadbeef"


def test_at_ai_ping_on_channel_tapbacks_once_and_acks_by_dm():
    on_receive, iface, rec, _ = build_ns(radio_check="ACK,0 hops,8.25 dB")
    on_receive(packet=pkt("@ai ping"), interface=iface)
    assert len(rec["tapbacks"]) == 1
    assert iface.broadcasts == []
    assert iface.dms[0]["text"].startswith("ACK")
    assert rec["queued"] == []


def test_channel_reply_dm_off_restores_v24_broadcast():
    on_receive, iface, rec, _ = build_ns(channel_reply_dm=False)
    on_receive(packet=pkt("@ai hello"), interface=iface)
    assert rec["tapbacks"] == []
    rec["queued"][0][3]("answer")
    assert iface.dms == []
    assert iface.broadcasts[0]["channelIndex"] == 0


def test_channel_reply_dm_off_restores_v24_channel_pong():
    on_receive, iface, rec, _ = build_ns(channel_reply_dm=False, radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping"), interface=iface)
    assert rec["tapbacks"] == []
    assert iface.broadcasts[0]["channelIndex"] == 0


def test_tapback_without_a_packet_id_is_skipped():
    _, _, _, ns = build_ns()
    assert ns["channel_ack_tapback"](FakeIface(), 0, None, "!x", "x") is None


def test_tapback_failure_never_stops_the_answer():
    on_receive, iface, rec, ns = build_ns()

    def boom(*a, **k):
        raise RuntimeError("radio busy")

    ns["_send_tapback"] = boom
    ack_fn, _ = _function("channel_ack_tapback", ns)
    ns["channel_ack_tapback"] = ack_fn
    on_receive2, _ = _function("on_receive", ns)
    on_receive2(packet=pkt("@ai hello"), interface=iface)
    assert len(rec["queued"]) == 1
