"""v23 per-collection retrieval tests; bridge.py is never imported."""
import ast
import io
import os

BRIDGE = os.path.join(os.path.dirname(__file__), "bridge.py")
SRC = io.open(BRIDGE, encoding="utf-8").read()


def _extract(name, extra=None):
    tree = ast.parse(SRC)
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    ns = dict(extra or {})
    exec(compile(ast.Module(body=[node], type_ignores=[]), BRIDGE, "exec"), ns)
    return ns[name]


def test_env_parser_forms_and_empty_default():
    parse = _extract("parse_qdrant_collections")
    assert parse("legacy", "base", .65, 8) == [("legacy", .65, 8)]
    assert parse("manuals:.5", "base", .65, 8) == [("manuals", .5, 8)]
    assert parse("manuals:.5:3", "base", .65, 8) == [("manuals", .5, 3)]
    assert parse("", "base", .65, 8) == [("base", .65, 8)]


def test_env_parser_malformed_falls_back_and_logs():
    logs = []
    parse = _extract("parse_qdrant_collections")
    assert parse("manuals:nope:bad,:.2:2", "base", .65, 8, logs.append) == [
        ("manuals", .65, 8), ("base", .65, 8)]
    assert logs == [
        "qdrant: bad collection entry manuals:nope:bad, using defaults",
        "qdrant: bad collection entry :.2:2, using defaults"]


def _pack(results, configs, budget):
    return _extract("build_qdrant_pack")(results, configs, budget)


def _hits(prefix, scores):
    return [{"score": score, "payload": {"text": prefix + str(i)}}
            for i, score in enumerate(scores, 1)]


def _texts(hits):
    return [h["payload"]["text"] for h in hits]


def test_pack_round_robin_env_priority_slots_and_budget():
    results = [_hits("a", [.9, .8, .7]), _hits("b", [.95, .85, .75])]
    configs = [("a", .0, 2), ("b", .0, 1)]
    assert _texts(_pack(results, configs, 3)) == ["a1", "b1", "a2"]
    assert _texts(_pack(results, configs, 2)) == ["a1", "b1"]


def test_spare_budget_fills_leftovers_score_desc_after_caps():
    results = [_hits("a", [.9, .6]), _hits("b", [.8, .7])]
    configs = [("a", .0, 1), ("b", .0, 1)]
    assert _texts(_pack(results, configs, 4)) == ["a1", "b1", "b2", "a2"]


def test_per_collection_floor_and_all_empty_bail_signal():
    configs = [("a", .8, 2), ("b", .5, 2)]
    assert _texts(_pack([_hits("a", [.79]), _hits("b", [.51])], configs, 8)) == ["b1"]
    assert _pack([_hits("a", [.79]), _hits("b", [.49])], configs, 8) == []


def test_one_collection_error_frees_budget_to_rest():
    configs = [("down", .5, 3), ("up", .5, 1)]
    assert _texts(_pack([None, _hits("u", [.9, .8, .7])], configs, 3)) == ["u1", "u2", "u3"]


def test_single_bare_collection_matches_legacy_selection():
    hits = _hits("x", [.91, .80, .66, .64])
    # v22 selected score-desc hits at/above its global floor, trimmed to top-k.
    legacy = [h for h in hits if h["score"] >= .65][:3]
    assert _pack([hits], [("only", .65, 3)], 3) == legacy


def test_health_counter_and_banner_are_wired():
    assert '"qdrant_kept_by_collection": dict(qdrant_kept_by_collection)' in SRC
    assert "mesh-ai-bridge v23 starting" in SRC
