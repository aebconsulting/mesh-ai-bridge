"""v25 native tool-loop and geocode-ranking tests; radio-free AST harnesses."""
import ast
import io
import json
import os
import re


BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()
TREE = ast.parse(SRC)


def _node(name, kind=ast.FunctionDef):
    return next(n for n in TREE.body if isinstance(n, kind) and getattr(n, "name", None) == name)


class _Resp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class _GetRequests:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append({"url": url, "params": params, "timeout": timeout})
        return _Resp(self.payload)


def _geocode(place, payload):
    requests = _GetRequests(payload)
    ns = {"re": re, "requests": requests, "NET_TIMEOUT_S": 6,
          "_geo_cache": {}, "_US_STATE_ABBR": {"Florida": "FL", "Illinois": "IL"},
          "log": lambda *args: None}
    exec(compile(ast.Module(body=[_node("_geocode")], type_ignores=[]), BRIDGE, "exec"), ns)
    return ns["_geocode"](place), requests.calls


def _county_result():
    return {"results": [
        {"name": "Broward Estates", "admin2": "Broward", "admin1": "Florida",
         "country_code": "US", "latitude": 26.126, "longitude": -80.193,
         "population": 3777, "feature_code": "PPL"},
        {"name": "Broward County Heliport", "admin2": "Broward", "admin1": "Florida",
         "country_code": "US", "latitude": 26.12, "longitude": -80.14,
         "feature_code": "AIRH"},
    ]}


def test_geocode_broward_uses_county_label_path():
    result, calls = _geocode("Broward", _county_result())
    assert result == (26.126, -80.193, "Broward County, FL")
    assert calls[0]["params"] == {"name": "Broward", "count": 10}


def test_geocode_strips_trailing_county_suffix():
    result, calls = _geocode("Broward County", _county_result())
    assert result[2] == "Broward County, FL"
    assert calls[0]["params"]["name"] == "Broward"


def test_geocode_exact_city_beats_same_named_speck():
    payload = {"results": [
        {"name": "Springfield", "admin1": "Tiny", "country_code": "US",
         "latitude": 1, "longitude": 2, "population": 20, "feature_code": "PPL"},
        {"name": "Springfield", "admin1": "Illinois", "country_code": "US",
         "latitude": 39.8, "longitude": -89.6, "population": 115000,
         "feature_code": "PPLA2"},
    ]}
    result, _ = _geocode("Springfield", payload)
    assert result == (39.8, -89.6, "Springfield, IL, US")


def test_geocode_no_results_returns_none():
    result, _ = _geocode("Zorblaxia", {"results": []})
    assert result is None


def test_geocode_zip_still_routes_to_zippopotam():
    payload = {"places": [{"latitude": "25.79", "longitude": "-80.13",
                            "place name": "Miami Beach", "state abbreviation": "FL"}]}
    result, calls = _geocode("33139", payload)
    assert result == (25.79, -80.13, "Miami Beach, FL 33139")
    assert calls[0]["url"] == "https://api.zippopotam.us/us/33139"
    assert calls[0]["params"] is None


def _tool_schema():
    assignment = next(n for n in TREE.body if isinstance(n, ast.Assign)
                      and any(getattr(t, "id", "") == "_LLM_TOOLS" for t in n.targets))
    return ast.literal_eval(assignment.value)


def test_tool_schema_has_both_tools_and_optional_weather_place():
    tools = _tool_schema()
    by_name = {t["function"]["name"]: t["function"] for t in tools}
    assert set(by_name) == {"get_weather", "web_search"}
    assert by_name["get_weather"]["parameters"]["required"] == []
    assert by_name["web_search"]["parameters"]["required"] == ["query"]


class _PostRequests:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        return _Resp(self.payloads.pop(0))


def _ask(payloads, *, api="ollama", net_backup=True, online=True,
         weather=lambda place, sender=None: "weather data",
         search=lambda query: "search data", sender="!abc"):
    requests = _PostRequests(payloads)
    ns = {
        "requests": requests, "re": re, "json": json,
        "LLM_API": api, "LLM_BASE": "http://ollama:11434/v1", "MODEL": "test-model",
        "MAX_TOKENS": 600, "TIMEOUT": 120, "LLM_THINK": False, "LLM_NUM_CTX": 24576,
        "NET_BACKUP": net_backup, "_net_online": lambda: online,
        "_LLM_TOOLS": _tool_schema(), "get_weather": weather, "web_search": search,
    }
    nodes = [_node("_execute_tool_call"), _node("ask_llm")]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), BRIDGE, "exec"), ns)
    messages = [{"role": "user", "content": "question"}]
    out = ns["ask_llm"](messages, sender=sender)
    return out, requests.calls


def test_offline_omits_tools_key_entirely():
    out, calls = _ask([{"message": {"content": "offline answer"}}], online=False)
    assert out == "offline answer"
    assert "tools" not in calls[0]["json"]


def test_net_backup_off_omits_tools_without_probing():
    out, calls = _ask([{"message": {"content": "disabled answer"}}], net_backup=False)
    assert out == "disabled answer"
    assert "tools" not in calls[0]["json"]


def test_online_ollama_advertises_both_tools():
    _, calls = _ask([{"message": {"content": "plain answer"}}])
    assert [t["function"]["name"] for t in calls[0]["json"]["tools"]] == [
        "get_weather", "web_search"]


def _executor(call, weather=lambda place, sender=None: "weather data",
              search=lambda query: "search data"):
    ns = {"json": json, "get_weather": weather, "web_search": search}
    exec(compile(ast.Module(body=[_node("_execute_tool_call")], type_ignores=[]),
                 BRIDGE, "exec"), ns)
    return ns["_execute_tool_call"](call, sender="!node")


def test_unknown_tool_returns_json_error_result():
    result = _executor({"function": {"name": "invented", "arguments": {}}})
    assert result["role"] == "tool"
    assert "unknown tool" in json.loads(result["content"])["error"]


def test_raising_tool_returns_json_error_result():
    def timeout(place, sender=None):
        raise TimeoutError("weather timed out")
    result = _executor({"function": {"name": "get_weather", "arguments": "{}"}},
                       weather=timeout)
    assert json.loads(result["content"]) == {"error": "weather timed out"}


def test_empty_tool_result_returns_json_error_result():
    result = _executor({"function": {"name": "web_search", "arguments": {"query": "x"}}},
                       search=lambda query: "")
    assert "no data" in json.loads(result["content"])["error"]


def test_tool_loop_is_one_round_and_orders_assistant_then_tool_result():
    executed = []
    first_call = {"function": {"name": "get_weather", "arguments": {"place": "Broward"}}}
    second_call = {"function": {"name": "web_search", "arguments": {"query": "must not run"}}}
    payloads = [
        {"message": {"role": "assistant", "content": "", "tool_calls": [first_call]}},
        {"message": {"role": "assistant", "content": " final  answer ",
                     "tool_calls": [second_call]}},
    ]

    def weather(place, sender=None):
        executed.append(("weather", place, sender))
        return "Current verified weather"

    def search(query):
        executed.append(("search", query))
        return "should not happen"

    out, calls = _ask(payloads, weather=weather, search=search)
    assert out == "final answer"
    assert executed == [("weather", "Broward", "!abc")]
    assert len(calls) == 2
    assert "tools" in calls[0]["json"]
    assert "tools" not in calls[1]["json"]
    followup = calls[1]["json"]["messages"]
    assert followup[-2]["role"] == "assistant"
    assert followup[-2]["tool_calls"] == [first_call]
    assert followup[-1] == {"role": "tool", "content": "Current verified weather",
                            "tool_name": "get_weather"}


def test_openai_mode_never_sends_tools():
    payload = {"choices": [{"message": {"content": "openai answer"}}]}
    out, calls = _ask([payload], api="openai")
    assert out == "openai answer"
    assert len(calls) == 1
    assert "tools" not in calls[0]["json"]


def test_build_messages_keeps_plain_user_query():
    ns = {
        "SYSPROMPT": "system", "CHUNK": 190, "MAX_CHUNKS_DM": 3, "MAX_CHUNKS": 2,
        "library_context": lambda query: "", "weather_context": lambda: "",
        "get_facts": lambda: [], "get_history": lambda sender: [],
    }
    exec(compile(ast.Module(body=[_node("build_messages")], type_ignores=[]), BRIDGE, "exec"), ns)
    query = "whats the weather in broward"
    assert ns["build_messages"]("!node", query)[-1] == {"role": "user", "content": query}
