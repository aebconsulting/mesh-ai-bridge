# Bridge v24: per-channel bot on/off (@ai + radio-check pongs)

**Date:** 2026-08-10
**Status:** Approved (Aaron: "I need an option to turn off and on bots per channel")
**Ships as:** mesh-ai-bridge image `:v16` (bridge.py v24). Rollback `:v15`.
**Companion:** dashboard v41 adds the UI toggle (separate spec in the
nomad-mesh-dashboard repo); this bridge half is independently deployable and
fully usable via curl.

## Background

`ALLOWED_CHANNELS` (live: `0,1,2`) is one knob gating three unrelated things:
operator/API sends, @ai channel replies, and channel radio-check pongs. With
FloridaMesh (ch2) joined, Aaron needs the BOT traffic (@ai replies + pongs)
switchable per channel WITHOUT losing the ability to send there — and the
switch must be a runtime toggle, not an env edit + container recreate.

## Design

### New runtime setting: `ai_channels`

Semantics: the set of channel indexes the bots SPEAK on. It gates exactly two
paths, both channel-TX:

1. Channel radio-check pongs — `on_receive`, the branch currently reading
   `elif (RADIO_CHECK_CHANNEL and ch in ALLOWED and radio_check_allowed(...)`
   → `ch in ALLOWED` becomes `ch in ai_channels`.
2. @ai channel queries — `on_receive`, the non-DM gate currently reading
   `if ch not in ALLOWED: return` → becomes `if ch not in ai_channels: return`
   (queries on a bots-off channel are ignored entirely: not queued, not
   rate-limit-charged; they still land in msg_log like all inbound text).

NOT gated by it (unchanged): DM @ai replies and DM radio-checks (private,
no shared airtime — always answered), the send API's `ALLOWED` check, MeshWX,
and every logging path. `RADIO_CHECK_CHANNEL` keeps its meaning as the global
channel-pong master switch, ANDed as today.

Invariant: `ai_channels ⊆ ALLOWED` — enforced at every write (`& ALLOWED`),
so the bots can never speak where the operator can't send.

### Env default + persisted override

```python
# after the ALLOWED parse:
_ai_env = os.environ.get("AI_CHANNELS", "").strip()
AI_DEFAULT = ({int(c) for c in _ai_env.split(",") if c.strip() != ""} & ALLOWED) if _ai_env else set(ALLOWED)
ai_channels = set(AI_DEFAULT)
```

Unset env = bots on every ALLOWED channel — exactly v23 behavior, zero deploy
surprise. A `settings` table row overrides the env default at startup, so a
runtime toggle survives restarts and container recreates:

- `db()` gains `CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)`
  alongside the other CREATE IF NOT EXISTS statements.
- `load_ai_channels()` — called once in `main()` before radio connect: reads
  key `ai_channels` (JSON int list), intersects with `ALLOWED`, replaces the
  global; any failure logs and keeps the env default (never crashes startup).
- `set_ai_channel(ch, enabled)` — copies the set, adds/discards, UPSERTs
  `json.dumps(sorted(next_set))` into settings, THEN swaps the global
  (readers on the radio thread see old-or-new, never partial), returns the
  new sorted list.

### API (SendHandler, port 8700)

- `GET /api/ai_channels` — unauthenticated like `/api/health` (read-only,
  docker-network-scoped): `{"ai_channels": [...], "allowed_channels": [...]}`.
- `POST /api/ai_channels` — same `X-Send-Token` hmac gate as `/api/send`.
  Body `{"channel": <int>, "enabled": <bool>}`. Validation (each → 400 with a
  named error): body must be a JSON object; `channel` must be an int, NOT a
  bool (`isinstance(ch, bool)` rejected first — the classic trap), 0..7;
  `enabled` must be a bool; enabling a channel not in `ALLOWED` → 400
  `"channel not allowed"` (disabling one is a harmless no-op, accepted).
  Success: `{"ok": true, "ai_channels": [...]}`.
- `/api/health` gains `"ai_channels": sorted(ai_channels)` and
  `"allowed_channels": sorted(ALLOWED)`.

### Banner + version pins

Startup banner bumps `v23` → `v24` and appends ` ai={sorted(ai_channels)}`
after the existing `channels={}` field. **`test_bridge_v17.py` and
`test_bridge_v18.py` pin the banner version string — both pins MUST move to
v24** (documented trap; the suite fails otherwise).

## Tests (new `test_bridge_v24.py`, following the existing radio-free suite patterns)

1. Env parse: unset `AI_CHANNELS` → equals `ALLOWED`; `"0"` under
   `ALLOWED={0,1,2}` → `{0}`; entries outside `ALLOWED` are dropped; blank
   segments ignored.
2. `set_ai_channel`: add + remove round-trip; persists (fresh
   `load_ai_channels()` against the same temp DB restores the toggled set);
   result always ⊆ `ALLOWED`.
3. Endpoint validation: bool channel rejected; channel 8 rejected; missing
   `enabled` rejected; enabling non-ALLOWED rejected; no/bad token → 401.
4. Gating: with `ai_channels={0}`, a channel-1 radio check produces NO pong
   send while a channel-0 one does; a channel-1 `@ai` query is dropped before
   the queue; a DM `@ai` query and DM ping are answered regardless.
5. Banner pin updates in v17/v18 test files.

Full suite must stay green (204 tests + new ones).

## Deploy

Standard bridge loop: build `:v16` on aibox (`~/mesh-ai-bridge-build`),
guarded image-only PUT carrying all 26 env entries verbatim (script pattern
`~/deploy_bridge_v14.py`; assert live image is `:v15` first — tag-collision
lesson). No env additions required (unset `AI_CHANNELS` = current behavior).
Verify: banner `v24 ... ai=[0, 1, 2]`, `/api/health` shows the fields, then a
live toggle round-trip:
`POST /api/ai_channels {"channel":2,"enabled":false}` → health shows `[0,1]`
→ container restart → still `[0,1]` → toggle back on.
ghcr push + `/opt/mesh-ai-bridge/bridge.py` sync + public repo push = Aaron.
