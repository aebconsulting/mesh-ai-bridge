"""v14 radio-check responder tests — radio-free (ast-extraction harness,
same pattern as test_bridge_acks.py: bridge.py is never imported)."""
import ast, io, os

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


def _extract(func_name, extra_globals=None):
    tree = ast.parse(SRC)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            mod = ast.Module(body=[node], type_ignores=[])
            ns = dict(extra_globals or {})
            exec(compile(mod, BRIDGE, "exec"), ns)
            return ns[func_name], ns
    raise AssertionError("function {} not found in bridge.py".format(func_name))


def _rc():
    fn, _ = _extract("radio_check_reply", {"RADIO_CHECKS": {"ping": "ACK", "test": "ACK"}})
    return fn


def test_ping_direct_with_snr():
    fn = _rc()
    assert fn("ping", {"hopStart": 3, "hopLimit": 3, "rxSnr": 8.25}, 236) ==         "ACK,0 hops,8.25 dB,\"@ai\" up,236 nodes"


def test_ping_direct_without_snr():
    fn = _rc()
    assert fn("ping", {"hopStart": 3, "hopLimit": 3}) == "ACK,0 hops,\"@ai\" up"


def test_ping_multihop_reports_hop_count():
    fn = _rc()
    assert fn("ping", {"hopStart": 3, "hopLimit": 1}, 10) ==         "ACK,2 hops,\"@ai\" up,10 nodes"
    assert fn("ping", {"hopStart": 3, "hopLimit": 2}) == "ACK,1 hop,\"@ai\" up"
    # rxSnr on a relayed packet is OUR link to the last relay, not the sender's
    assert fn("ping", {"hopStart": 3, "hopLimit": 1, "rxSnr": 8.25}, 10) ==         "ACK,2 hops,\"@ai\" up,10 nodes"


def test_ping_no_hop_data_bare_word():
    fn = _rc()
    assert fn("ping", {}) == "ACK,\"@ai\" up"


def test_test_word():
    fn = _rc()
    assert fn("test", {"hopStart": 5, "hopLimit": 4}) == "ACK,1 hop,\"@ai\" up"


def test_case_and_punctuation_normalized():
    fn = _rc()
    assert fn("  PING! ", {}) == "ACK,\"@ai\" up"
    assert fn("Test?", {}) == "ACK,\"@ai\" up"


def test_non_checks_return_none():
    fn = _rc()
    for q in ("ping me later", "testing", "what is ping", "", None, "pingtest"):
        assert fn(q, {}) is None, q


def test_reply_fits_one_lora_chunk():
    fn = _rc()
    worst = fn("test", {"hopStart": 7, "hopLimit": 0, "rxSnr": -20.25}, 99999)
    assert len(worst.encode("utf-8")) < 190


def test_bool_and_malformed_fields_are_safe():
    fn = _rc()
    # bools are int subclasses; malformed hopStart<hopLimit means unknown, not negative
    assert fn("ping", {"hopStart": True, "hopLimit": True}) == "ACK,\"@ai\" up"
    assert fn("ping", {"hopStart": 1, "hopLimit": 3}) == "ACK,\"@ai\" up"
    assert fn("ping", {"hopStart": 3, "hopLimit": 3, "rxSnr": True}) == "ACK,0 hops,\"@ai\" up"
    assert fn("ping", {}, True) == "ACK,\"@ai\" up"


def test_wired_into_both_paths():
    # @ai path: after dedup, before the cooldown block; bare-DM path inside `if not is_ai`
    assert SRC.count("radio_check_reply(") >= 3          # def + 2 call sites
    # v15: both call sites pass total-known AND the live online count
    # (v18: live_online_count prefers MeshMonitor's view, falls back to count_online)
    assert "rc = radio_check_reply(query, packet, len(_nodes), live_online_count(_nodes, time.time()))" in SRC
    assert "rc = radio_check_reply(text, packet, len(_nodes), live_online_count(_nodes, time.time()))" in SRC
    # the @ai call must come AFTER the dedup guard and BEFORE the cooldown exemption comment
    i_dedup = SRC.index("dropping duplicate retransmit")
    i_rc = SRC.index("rc = radio_check_reply(query, packet,")
    i_more = SRC.index('query.lower() not in ("more", "continue")')
    assert i_dedup < i_rc < i_more


# ---------- v15: pong reports live mesh activity, not nodedb size ----------

def _co():
    fn, _ = _extract("count_online", {"ONLINE_WINDOW_S": 7200})
    return fn


def test_online_count_preferred_over_known():
    fn = _rc()
    assert fn("ping", {"hopStart": 3, "hopLimit": 3, "rxSnr": 8.25}, 236, 41) == \
        "ACK,0 hops,8.25 dB,\"@ai\" up,41 nodes"
    assert fn("test", {}, 10, 3) == "ACK,\"@ai\" up,3 nodes"


def test_online_missing_or_zero_falls_back_to_known():
    fn = _rc()
    # no online data (None) or a false-looking 0 -> old total-known tail
    assert fn("ping", {}, 236, None) == "ACK,\"@ai\" up,236 nodes"
    assert fn("ping", {}, 236, 0) == "ACK,\"@ai\" up,236 nodes"
    assert fn("ping", {}, 236, True) == "ACK,\"@ai\" up,236 nodes"
    assert fn("ping", {}, None, None) == "ACK,\"@ai\" up"


def test_online_reply_fits_one_lora_chunk():
    fn = _rc()
    worst = fn("test", {"hopStart": 7, "hopLimit": 0, "rxSnr": -20.25}, 99999, 99999)
    assert len(worst.encode("utf-8")) < 190


def test_count_online_windows_and_malformed():
    fn = _co()
    now = 100000.0
    nodes = {
        "!a": {"lastHeard": now - 60},        # fresh
        "!b": {"lastHeard": now - 7100},      # inside 2h
        "!c": {"lastHeard": now - 7300},      # stale
        "!d": {},                             # no field
        "!e": None,                           # malformed entry
        "!f": {"lastHeard": True},            # bool is not a timestamp
    }
    assert fn(nodes, now) == 2


def test_count_online_no_usable_data_returns_none():
    fn = _co()
    assert fn({}, 1000.0) is None
    assert fn(None, 1000.0) is None
    assert fn({"!a": {}, "!b": None, "!c": {"lastHeard": False}}, 1000.0) is None


# ---------- v21: "ACK" prefix, comma-packed, "nodes" tail ----------

def test_v21_exact_wire_format():
    """The operator-specified shape: ACK,<n> hops,"@ai" up,<n> nodes (SNR only when direct).
    Pinned literally because this string IS the wire format, and every byte is airtime."""
    fn = _rc()
    direct = fn("ping", {"hopStart": 3, "hopLimit": 3, "rxSnr": 10.25}, 300, 132)
    relayed = fn("test", {"hopStart": 3, "hopLimit": 1}, 300, 132)
    assert direct == 'ACK,0 hops,10.25 dB,"@ai" up,132 nodes'
    assert relayed == 'ACK,2 hops,"@ai" up,132 nodes'
    # v20 was 47 B direct / 37 B relayed; the ACK+comma-pack must not regress that
    assert len(direct.encode("utf-8")) == 38
    assert len(relayed.encode("utf-8")) == 29


def test_v21_is_pure_ascii_and_unspaced():
    fn = _rc()
    for pkt in ({"hopStart": 3, "hopLimit": 3, "rxSnr": -14.5}, {"hopStart": 7, "hopLimit": 0}, {}):
        for word in ("ping", "test"):
            out = fn(word, pkt, 300, 132)
            out.encode("ascii")                 # raises if a multi-byte char crept back in
            assert ", " not in out, out         # comma-packed: no space after any separator
            assert out.startswith("ACK"), out


def test_v21_both_words_answer_ack():
    """ping and test are indistinguishable in the reply - the ACK is about the link,
    not about which word was typed."""
    fn = _rc()
    assert fn("ping", {}, 300, 132) == fn("test", {}, 300, 132) == 'ACK,"@ai" up,132 nodes'


def _rca():
    fn, _ = _extract("radio_check_allowed")
    return fn


def test_channel_cooldown_allows_then_blocks():
    fn = _rca()
    last = {}
    assert fn("!a", 1000.0, last, 120) is True
    assert fn("!a", 1060.0, last, 120) is False    # 60s later: blocked
    assert fn("!a", 1121.0, last, 120) is True     # 121s later: allowed again
    assert fn("!b", 1060.0, last, 120) is True     # other senders independent


def test_channel_path_wired_with_guards():
    # channel pong: env-gated, ALLOWED-gated, cooldown-gated, threaded via replyId
    assert "RADIO_CHECK_CHANNEL and ch in ALLOWED" in SRC
    assert "radio_check_allowed(sender, time.time(), _rc_last, RADIO_CHECK_COOLDOWN_S)" in SRC
    i_dm = SRC.index("if is_dm:", SRC.index("Bare \"ping\"/\"test\" is a radio check"))
    i_ch = SRC.index("elif (RADIO_CHECK_CHANNEL")
    assert i_dm < i_ch
