"""v19 ask_llm() native /api/chat tests -- radio-free (ast-extraction harness, same
pattern as test_bridge_v18.py: bridge.py is never imported). Covers the LLM_API
openai<->ollama switch, /v1 stripping, think + options.num_ctx plumbing, and the
<think> strip / whitespace collapse that both paths share."""
import ast, io, os, re

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


class _Resp:
    def __init__(self, payload):
        self._p = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._p


class _Req:
    """Stand-in for the `requests` module: captures post() calls, returns a canned body."""
    def __init__(self, payload):
        self._payload = payload
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        return _Resp(self._payload)


def _run(cfg, resp, messages=None):
    req = _Req(resp)
    g = {
        "requests": req, "re": re,
        "LLM_API": cfg.get("LLM_API", "openai"),
        "LLM_BASE": cfg.get("LLM_BASE", "http://x:11434/v1"),
        "MODEL": cfg.get("MODEL", "test-model"),
        "MAX_TOKENS": cfg.get("MAX_TOKENS", 600),
        "TIMEOUT": cfg.get("TIMEOUT", 120),
        "LLM_THINK": cfg.get("LLM_THINK", False),
        "LLM_NUM_CTX": cfg.get("LLM_NUM_CTX", 0),
    }
    fn = None
    for node in ast.parse(SRC).body:
        if isinstance(node, ast.FunctionDef) and node.name == "ask_llm":
            exec(compile(ast.Module(body=[node], type_ignores=[]), BRIDGE, "exec"), g)
            fn = g["ask_llm"]
            break
    assert fn is not None, "ask_llm not found in bridge.py"
    out = fn(messages or [{"role": "user", "content": "hi"}])
    return out, req.calls


OLLAMA_OK = {"message": {"content": "hello there"}}
OPENAI_OK = {"choices": [{"message": {"content": "hello there"}}]}


def test_ollama_posts_to_api_chat_and_strips_v1():
    out, calls = _run({"LLM_API": "ollama", "LLM_BASE": "http://x:11434/v1",
                       "LLM_NUM_CTX": 8192}, OLLAMA_OK)
    assert len(calls) == 1
    assert calls[0]["url"] == "http://x:11434/api/chat"
    assert out == "hello there"


def test_ollama_body_has_think_and_options():
    _, calls = _run({"LLM_API": "ollama", "LLM_THINK": False,
                     "LLM_NUM_CTX": 8192, "MAX_TOKENS": 600}, OLLAMA_OK)
    body = calls[0]["json"]
    assert body["think"] is False
    assert body["stream"] is False
    assert body["options"]["num_ctx"] == 8192
    assert body["options"]["num_predict"] == 600
    assert "max_tokens" not in body            # native uses options.num_predict, not top-level


def test_ollama_think_true_passes_through():
    _, calls = _run({"LLM_API": "ollama", "LLM_THINK": True}, OLLAMA_OK)
    assert calls[0]["json"]["think"] is True


def test_ollama_num_ctx_zero_omits_option():
    _, calls = _run({"LLM_API": "ollama", "LLM_NUM_CTX": 0}, OLLAMA_OK)
    assert "num_ctx" not in calls[0]["json"]["options"]
    assert "num_predict" in calls[0]["json"]["options"]


def test_ollama_base_without_v1():
    _, calls = _run({"LLM_API": "ollama", "LLM_BASE": "http://x:11434"}, OLLAMA_OK)
    assert calls[0]["url"] == "http://x:11434/api/chat"


def test_ollama_base_trailing_slash_v1_stripped():
    _, calls = _run({"LLM_API": "ollama", "LLM_BASE": "http://x:11434/v1/"}, OLLAMA_OK)
    assert calls[0]["url"] == "http://x:11434/api/chat"


def test_openai_default_posts_chat_completions():
    out, calls = _run({"LLM_API": "openai", "LLM_BASE": "http://x:11434/v1",
                       "MAX_TOKENS": 600}, OPENAI_OK)
    assert calls[0]["url"] == "http://x:11434/v1/chat/completions"
    assert calls[0]["json"]["max_tokens"] == 600
    assert "think" not in calls[0]["json"]
    assert out == "hello there"


def test_think_block_stripped_native():
    resp = {"message": {"content": "<think>deliberation here</think>final answer"}}
    out, _ = _run({"LLM_API": "ollama"}, resp)
    assert out == "final answer"


def test_think_block_stripped_openai():
    resp = {"choices": [{"message": {"content": "<think>x</think>ans"}}]}
    out, _ = _run({"LLM_API": "openai"}, resp)
    assert out == "ans"


def test_whitespace_collapsed():
    resp = {"message": {"content": "line one\n\n  line   two"}}
    out, _ = _run({"LLM_API": "ollama"}, resp)
    assert out == "line one line two"
