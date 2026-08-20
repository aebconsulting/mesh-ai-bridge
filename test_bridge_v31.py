"""v31: check the nodedb for a public key BEFORE answering by DM.

A node the base holds no key for cannot receive a DM at all - that is exactly what
PKI_SEND_FAIL_PUBLIC_KEY reports - so it is answered on the channel instead.
"""
import io
import os

from test_bridge_v26 import _function, build_ns, pkt

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


class Iface(object):
    def __init__(self, nodes=None):
        self.nodes = nodes


def _can_dm(enabled=True):
    fn, _ = _function("can_dm", {"os": os, "PREFLIGHT_PKI": enabled})
    return fn


KEYED = {"!aa": {"user": {"longName": "TRON", "publicKey": "AbCdEf=="}}}
# the real shape of a node heard but never introduced: placeholder name, no key
KEYLESS = {"!bb": {"user": {"longName": "Node !bb"}}}


def test_node_with_a_key_is_dmable():
    assert _can_dm()(Iface(KEYED), "!aa") is True


def test_node_without_a_key_is_not():
    assert _can_dm()(Iface(KEYLESS), "!bb") is False


def test_empty_public_key_counts_as_missing():
    assert _can_dm()(Iface({"!cc": {"user": {"publicKey": ""}}}), "!cc") is False


def test_node_absent_from_the_nodedb_is_not_dmable():
    assert _can_dm()(Iface(KEYED), "!zz") is False


def test_node_with_no_user_record_is_not_dmable():
    assert _can_dm()(Iface({"!dd": {}}), "!dd") is False


def test_unreadable_nodedb_fails_OPEN():
    # A nodedb hiccup must not silently push private answers onto a channel; attempt
    # the DM and let the v30 fallback catch a refusal.
    class Broken(object):
        @property
        def nodes(self):
            raise RuntimeError("vns hiccup")
    assert _can_dm()(Broken(), "!aa") is True


def test_missing_nodes_attribute_fails_open():
    assert _can_dm()(object(), "!aa") is True


def test_empty_nodedb_fails_open():
    # The shape right after a reconnect. Treating it as keyless would broadcast every
    # answer to the channel until the db repopulated.
    assert _can_dm()(Iface({}), "!aa") is True
    assert _can_dm()(Iface(None), "!aa") is True


def test_disabled_always_allows_the_dm():
    assert _can_dm(enabled=False)(Iface(KEYLESS), "!bb") is True


def test_keyless_asker_gets_the_answer_on_the_channel():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), has_key=False)
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    rec["queued"][0][3]("answer")
    assert iface.dms == [], "a DM here would be refused outright"
    assert iface.broadcasts[0]["channelIndex"] == 0
    assert iface.broadcasts[0]["text"] == "answer"


def test_keyless_asker_gets_no_tapback():
    # The answer IS on the channel, so a tapback would be the second message the
    # tapback exists to avoid.
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), has_key=False)
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    assert rec["tapbacks"] == []


def test_keyless_asker_registers_no_fallback():
    # Nothing was DM'd, so there is nothing to fall back from.
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), has_key=False)
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    rec["queued"][0][3]("answer")
    assert rec["fallbacks"] == []


def test_keyed_asker_still_gets_a_dm_and_a_tapback():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), has_key=True)
    on_receive(packet=pkt("@ai hello", ch=0), interface=iface)
    rec["queued"][0][3]("answer")
    assert iface.broadcasts == []
    assert iface.dms[0]["destinationId"] == "!deadbeef"
    assert len(rec["tapbacks"]) == 1


def test_keyless_radio_check_answers_on_the_channel():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), has_key=False,
                                         radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping", ch=0), interface=iface)
    assert iface.dms == []
    assert iface.broadcasts[0]["text"] == "ACK,0 hops"
    assert iface.broadcasts[0]["channelIndex"] == 0
    assert rec["tapbacks"] == []
    assert rec["fallbacks"] == []


def test_keyed_radio_check_still_dms_with_a_tapback():
    on_receive, iface, rec, _ = build_ns(ai_channels=(0,), has_key=True,
                                         radio_check="ACK,0 hops")
    on_receive(packet=pkt("ping", ch=0), interface=iface)
    assert iface.broadcasts == []
    assert iface.dms[0]["text"] == "ACK,0 hops"
    assert len(rec["tapbacks"]) == 1


def test_dm_asker_is_unaffected_by_the_check():
    # A DM arrived from them, so the key question is moot; never broadcast a DM reply.
    on_receive, iface, rec, _ = build_ns(has_key=False)
    on_receive(packet=pkt("@ai hello", to=111), interface=iface)
    rec["queued"][0][3]("answer")
    assert iface.broadcasts == []
    assert iface.dms[0]["destinationId"] == "!deadbeef"


def test_v30_fallback_is_retained_for_races():
    # The check cannot see a key evicted between check and send, so the fallback stays.
    assert "channel_fallback(req, interface, state)" in SRC
    assert 'if state.startswith("failed:PKI"):' in SRC


def test_kill_switch_pinned():
    # v32: opt-IN now - a keyless asker gets silence, not a channel broadcast
    assert 'PREFLIGHT_PKI = os.environ.get("PREFLIGHT_PKI", "0")' in SRC


def test_no_channel_response_is_the_DEFAULT_POSTURE():
    """Operator rule after the 2026-08-19 ban: no channel responses, DM only.

    Both paths that can put a reply on a channel must be opt-IN. This is not style:
    those paths broadcast 10 responder-status ACKs on MediumFast, which a third-party
    gateway carried to the statewide broker even though our own uplink was off and our
    mqtt-proxy had been dead 45 hours. Treat MediumFast as statewide.
    """
    assert 'PREFLIGHT_PKI = os.environ.get("PREFLIGHT_PKI", "0")' in SRC
    assert 'FALLBACK_ON_PKI = os.environ.get("FALLBACK_ON_PKI", "0")' in SRC
