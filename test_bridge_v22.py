"""v22 anti-collision delay tests — radio-free (ast-extraction harness,
same pattern as test_bridge_v14.py: bridge.py is never imported).

Radio-check replies must be HELD (base + random jitter) before TX: an instant
reply collides with the ping's own rebroadcast flood and with the other
auto-responder bots answering the same ping — hidden-node traffic our
carrier-sense can't hear. The hold is scheduled via timer, never a sleep,
because on_receive runs on the radio pubsub thread."""
import ast, io, os
import random as _random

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


def _delay(base_env=3.0, jitter_env=2.0):
    fn, _ = _extract("radio_check_delay", {
        "RADIO_CHECK_DELAY_S": base_env,
        "RADIO_CHECK_JITTER_S": jitter_env,
        "random": _random,
    })
    return fn


class _FakeTimer:
    def __init__(self, delay, fn):
        self.delay, self.fn = delay, fn
        self.daemon = False
        self.started = False

    def start(self):
        self.started = True


def _sched(radio_check_delay=lambda: 3.0):
    fn, _ = _extract("schedule_radio_check_send", {
        "radio_check_delay": radio_check_delay,
        "threading": None,   # every test injects timer_factory; never reached
    })
    return fn


# ---- radio_check_delay ----

def test_delay_env_defaults_bounds():
    fn = _delay(3.0, 2.0)
    for _ in range(50):
        assert 3.0 <= fn() <= 5.0


def test_delay_jitter_edges():
    fn = _delay(3.0, 2.0)
    assert fn(rand=lambda a, b: a) == 3.0
    assert fn(rand=lambda a, b: b) == 5.0


def test_delay_zero_disables_and_skips_rng():
    fn = _delay(0.0, 0.0)

    def boom(a, b):
        raise AssertionError("rng must not be consulted when jitter is 0")

    assert fn(rand=boom) == 0.0


def test_delay_negative_env_floored():
    fn = _delay(-4.0, -2.0)
    assert fn(rand=lambda a, b: b) == 0.0


def test_delay_explicit_args_override_env():
    fn = _delay(3.0, 2.0)
    assert fn(base=1.5, jitter=0) == 1.5


# ---- schedule_radio_check_send ----

def test_schedule_inline_when_delay_zero():
    sched = _sched()
    fired = []

    def factory(d, fn):
        raise AssertionError("no timer may be created for an inline send")

    assert sched(lambda: fired.append(1), delay_s=0, timer_factory=factory) is None
    assert fired == [1]


def test_schedule_defers_and_starts_daemon_timer():
    sched = _sched()
    fired, made = [], []

    def factory(d, fn):
        t = _FakeTimer(d, fn)
        made.append(t)
        return t

    t = sched(lambda: fired.append(1), delay_s=2.5, timer_factory=factory)
    assert made and t is made[0]
    assert t.delay == 2.5 and t.started and t.daemon is True
    assert fired == []          # nothing sent inline while the hold runs
    t.fn()
    assert fired == [1]         # the held callable is the send itself


def test_schedule_uses_configured_delay_when_unspecified():
    sched = _sched(radio_check_delay=lambda: 4.25)
    made = []

    def factory(d, fn):
        t = _FakeTimer(d, fn)
        made.append(t)
        return t

    sched(lambda: None, timer_factory=factory)
    assert made[0].delay == 4.25


# ---- wiring pins ----

def test_all_three_reply_paths_are_held():
    # v30 shape - 1 def + 7 call sites. EVERY reply the radio thread can trigger is held,
    # because on_receive and on_routing both run on the meshtastic pubsub thread and an
    # inline TX there stalls packet processing (incl. ack correlation).
    #   3x lambda: _send_and_log(  -> bare-ping DM, the CHANNEL_REPLY_DM=0 v24 broadcast,
    #                                 and the v31 keyless-node channel answer
    #   1x _rc_dm                  -> bare-ping on a channel: the DM'd ACK (v26)
    #   1x lambda: send(rc)        -> the "@ai ping" query form
    #   2x _tx                     -> the channel tapback, and the v30 PKI fallback re-send
    assert SRC.count("schedule_radio_check_send(") >= 8
    assert SRC.count("schedule_radio_check_send(lambda: _send_and_log(") == 3
    assert "schedule_radio_check_send(lambda: send(rc))" in SRC
    assert "schedule_radio_check_send(_rc_dm)" in SRC
    assert SRC.count("schedule_radio_check_send(_tx)") == 2


def test_env_knob_defaults_pinned():
    assert 'RADIO_CHECK_DELAY_S = float(os.environ.get("RADIO_CHECK_DELAY_S", "3"))' in SRC
    assert 'RADIO_CHECK_JITTER_S = float(os.environ.get("RADIO_CHECK_JITTER_S", "2"))' in SRC
