# @ai v21 — tool-calling live data

**Date:** 2026-07-25
**Status:** IMPLEMENTED as bridge **v25** (commit ce1ce0a, 2026-08-17, 226 tests) — **NOT LIVE**. Deployed as image `:v17` + SYSTEM_PROMPT tools clause 2026-08-17 15:52Z and ROLLED BACK 15:59Z to `:v16` + prior prompt. Two blockers, measured live in the container: (1) under the FULL `build_messages` context (library chunks + v7 sensor weather line + facts + hard-limit) the brain calls the tool only ~1/4 — with the sensor line present it answers from the sensor reading 0/4; bare-prompt probe was 27/27, so it is a context-interaction problem, not a capability problem; (2) aibox Ollama (8GB) CUDA-OOMs on these longer requests (3 crashes in 5 min) — fix = `OLLAMA_KV_CACHE_TYPE=q8_0` in the ollama systemd override (Aaron sudo), then re-measure with a Ringer bakeoff (n>=8/variant: sensor line dropped-when-online vs annotated; library suppressed on tool-shaped turns) before redeploying as `:v18`. Rollback artifacts on aibox: `~/SYSTEM_PROMPT.bak-20260817-155224`, `~/rollback_bridge_v17.py`, `~/deploy_bridge_v17.py`, prompt `~/system_prompt_v25.txt`.
**Supersedes:** the v8 `NET_BACKUP` regex-gated context injection
**Rollback target:** bridge image `:v13` (bridge.py v20)

## Trigger

Aaron asked `@ai` for the weather in Broward. It answered for **"Browardale, FL"** — a place he
had never heard of — and the report was filed as "the AI hallucinated; give it internet access."

Both halves of that premise turned out to be wrong, and the real defects are elsewhere.

## Root causes (measured, not inferred)

### 1. `@ai` already has internet, and did not hallucinate

Live bridge log from the exact exchange:

```
02:22:34 net_backup: probe -> online
02:22:36 net_backup: live weather for Browardale, Florida, US in 0.5s
```

`NET_BACKUP=1`, `SEARX_URL=http://172.17.0.1:8095` (verified returning HTTP 200),
`NET_DEFAULT_PLACE=33321`. The bridge was online, fetched real Open-Meteo data in 0.5s, and
handed the model the display name `Browardale, Florida, US`. The model reported it faithfully.

**Browardale is a real place** — an unincorporated locality in Broward County at
26.1287, -80.19255, roughly 12 km from home. The temperature was probably accurate. Only the
*label* was unrecognizable.

### 2. `_geocode()` takes Open-Meteo's first hit blindly

`bridge.py:524` requests `count: 1`. For `Broward` the top hit is:

```json
{"name": "Browardale", "feature_code": "PPL", "population": null,
 "admin1": "Florida", "admin2": "Broward"}
```

An unpopulated speck outranks four other Broward-named specks, and the thing the user actually
meant survives only in the **discarded `admin2` field**. Asking for `"Broward County"` is worse:
the single result is *Broward County Civic Arena Heliport*.

### 3. The system prompt asserts the opposite of the truth

The live `SYSTEM_PROMPT` env contains *"and you have no internet access"* — the v14
anti-hallucination guardrail. Meanwhile the v8 weather path injects live data on the user turn
carrying *"do NOT add disclaimers about internet or data access"*. The model is told both things,
and which wins depends on whether a keyword regex matched.

Measured tool-call rate on `"whats the weather in broward"`, n=5 per arm:

| System prompt | Tool-call rate |
| --- | --- |
| Live (today), with the no-internet line | **1/5** |
| That line replaced with a tools line | 4/5 |
| Bare prompt | 5/5 |

The refusal it produces: *"I cannot provide real-time data like current weather as I have no
internet connection."* The prompt is actively suppressing a capability the bridge has.

Confirmed in production. The Browardale reply was chunked, and the second chunk said:

```
02:22:48 out  Browardale, FL. Current: 81F ... I am NOMAD.
02:22:56 out  I do not have internet access; this data comes from your local bridge link.
```

It delivered live internet weather and then denied having internet, in consecutive packets.

### 4. The regexes are the real ceiling

`_LIVE_WX_RE` and `_LIVE_SEARCH_RE` are fixed keyword lists. "what's the surf like at Hollywood
Beach" matches neither, so `@ai` gets no data and falls back to claiming no internet — while
SearXNG sits there returning 200. Every new phrasing is a new bug of this class.

### 5. `@ai` refers strangers to our private apps, and pads replies with filler

The system prompt ends its capability guardrail with *"say plainly that you cannot and point to
the Meridian dashboard."* The model applies that far past the intended case — it volunteers the
referral on plain knowledge questions nobody gated:

```
03:10:28 in   @ai how do i read SNR for meshtastic?
03:10:43 out  SNR indicates signal quality relative to noise in dB. Higher is better...
03:10:51 out  Use the Meridian dashboard to view real-time metrics. I cannot run commands
              or check live node status to provide current readings for your mesh.
```

Three problems. Meridian is **LAN-only** — the mesh has 130+ nodes and most of them are
strangers who cannot reach it, so the advice is useless to them and needlessly names internal
infrastructure. It arrives as a **second LoRa packet**, doubling airtime on a mesh that just
recovered from `MAX_RETRANSMIT` failures. And nobody asked.

The same replies also carry sign-off filler (`"I am NOMAD."`), unsolicited capability
disclaimers, and non-ASCII characters (`°` costs 2 bytes in UTF-8) — all of which v20 explicitly
stripped from the radio-check path for airtime reasons, but which still leak through the LLM
path.

Measured across 4 query types, n=6 each (flagging internal-app referrals, sign-offs, and
non-ASCII):

| Query | Live prompt | v21 prompt |
| --- | --- | --- |
| "how do i read SNR for meshtastic?" | 6/6 flagged | **0/6** |
| "whats a good antenna height" | 3/6 | **0/6** |
| "can you ping node RZRM for me" | 6/6 | **0/6** (and 185 -> 104 chars) |
| "how do i check if my messages are getting out" | 6/6 | **0/6** |

Generic advice naming the *official Meshtastic app* survives and should — that is correct
guidance for reading SNR, and is not one of our builds.

## Decisions

| Decision | Choice | Rationale |
| --- | --- | --- |
| Trigger mechanism | Real LLM tool-calling loop | Chosen over broadening the regex. Keyword lists always have holes. |
| Ambiguous place names | Resolve to the best real match, always state the resolved name | A wrong pick must be visible in the reply. |
| Latency | Accept ~4.2s, no holding packet | Extra packets cost airtime on a mesh that just recovered from `MAX_RETRANSMIT` failures. |
| Offline behavior | Send no `tools` array at all | Off-grid deployments behave exactly as today. |

## Architecture

Retire the two regexes and the user-turn injection. Replace with a tool loop over Ollama
`/api/chat` (already the transport since v19 — the `/v1` compat path silently drops
`options.num_ctx` and must not be used).

```
query -> pass 1 (tools advertised, only when online)
           |
           +-- no tool_calls -> reply as-is             (knowledge/library: unchanged cost)
           |
           +-- tool_calls -> execute -> pass 2 -> reply (live data: ~4.2s)
```

One round only, hard-capped. Tool results are appended as `{"role": "tool", ...}` messages.

The v8 internals — `_geocode`, `_revgeo`, `_node_latlon`, `_net_online`, the Open-Meteo fetch,
the SearXNG fetch, and both caches — are **reused, not rewritten**. Only the trigger and the
result ranking change. The v7 mesh-sensor weather line and the deterministic ping/test responder
are untouched.

### Tool schemas

```
get_weather(place?: string)
  "Current weather and today's outlook. Call for ANY weather question. OMIT place to use the
   asking radio's own GPS location — the bridge resolves it. Only pass place when the user
   names a different location."

web_search(query: string)
  "Search the live web for current events, prices, scores, schedules."
```

**`place` MUST be optional.** This is the single highest-impact detail in the design. With
`place` required and no city named, the model asks the user where they are instead of calling
the tool — the bridge already knows, and the user is on a 300-character radio link.

Measured, n=8 per query:

| Query | Required `place` | Optional `place` |
| --- | --- | --- |
| "whats the weather in broward" | 8/8 | 8/8 `{place: 'Broward'}` |
| "hows the weather looking" | **0/8** | **8/8** `{}` |
| "is it gonna rain tomorrow" | **0/8** | **8/8** `{}` |
| "whats the temp outside right now" | **0/8** | **8/8** `{}` |
| "weather in miami beach" | 8/8 | 8/8 `{place: 'Miami Beach'}` |
| "how do I treat a snake bite" | 0/8 | **0/8** (correct — answers from knowledge) |

40/40 on live queries, 0/8 on the knowledge query.

### Location resolution (unchanged v8 chain)

When `place` is omitted: asking node's GPS -> bridge node's GPS -> `NET_DEFAULT_PLACE`. Keeping
this in the bridge rather than the model means GPS, reverse-geocode caching, and the default all
keep working exactly as they do today.

### Geocode ranking (replaces `count: 1`)

1. Strip a trailing `county` / `parish` / `borough` before searching — `"Broward County"`
   otherwise returns a heliport.
2. Request `count=10`.
3. Score each candidate: exact case-insensitive name match `+1000`;
   `min(population, 500000)/1000`; `feature_code` starting `PPLA` (admin seat) `+300`, plain
   `PPL` `+10`; no population `-50`.
4. Take the highest scorer.
5. **Label:** if the query matches the winner's `admin2` but not its `name`, the user named a
   county — label it `"<admin2> County, <state>"`. Otherwise `"<name>, <state>, <country>"`.
6. No results -> return `""`; `@ai` says plainly it could not resolve the place.

Verified against the live API:

| Query | Label | Coords |
| --- | --- | --- |
| `Broward` | `Broward County, FL` | 26.126, -80.193 |
| `Broward County` | `Broward County, FL` | 26.126, -80.193 |
| `Miami Beach` | `Miami Beach, FL, US` | 25.791, -80.130 |
| `Fort Lauderdale` | `Fort Lauderdale, FL, US` | 26.122, -80.143 |
| `Tamarac` | `Tamarac, FL, US` | 26.213, -80.250 |
| `Zorblaxia` | no match — honest failure | — |

Note: `Broward` cannot resolve to *Fort Lauderdale*, because Open-Meteo's geocoder searches by
**name** and Fort Lauderdale is not named Broward. `Broward County, FL` is the correct answer —
it echoes back what was asked, and the coordinates sit inside the county, so the weather is the
same reading.

The US zip path (`zippopotam.us`, 5-digit fullmatch) is unchanged.

### System prompt

Two deletions:

1. Remove `", and you have no internet access"` (root cause 3).
2. Remove `"and point to the Meridian dashboard"`, leaving `"say plainly that you cannot, and
   stop there."` (root cause 5).

Two additions:

> You reach the internet ONLY by calling a tool. For any question about live or current
> conditions — weather, news, prices, scores, schedules — you MUST call the appropriate tool
> BEFORE replying. Never say you are checking or to wait a moment: call the tool in the same
> turn. The bridge knows the user's location, so NEVER ask them where they are — just call
> get_weather with no place. If a tool fails or returns nothing, say plainly you could not
> reach it.

> Answer ONLY what was asked. Never recommend, name, or refer the user to any website, app,
> dashboard or other service. Do not sign off, do not name yourself, and do not volunteer
> disclaimers about your capabilities or about where your data came from. Use plain ASCII
> only — no degree signs, em dashes or other non-ASCII characters; they cost double the
> airtime.

The second clause is deliberately absolute ("any website, app, dashboard or other service")
rather than naming Meridian. Naming it invites the model to reason about exceptions; a blanket
prohibition measured 0/24. It does not suppress generic advice that happens to mention the
official Meshtastic app, which is correct guidance and was still produced under the new prompt.

Every other guardrail clause stays verbatim — the "cannot ping/scan/read live mesh status" and
"NEVER invent node names, signal readings, timestamps, or network status" rules are load-bearing
against the v8-era fabrication failure class and are NOT relaxed.

This is an env change on the deployed app, so it ships as part of the deploy PUT, not the image.
It is independently deployable: the prompt fix alone resolves root causes 3 and 5 without the
new image, which makes it a usable fast path if the tool loop needs more bake time.

### Offline behavior

When `_net_online()` is false the bridge omits the `tools` array entirely. The model then has no
tool to call and reverts to today's honest "I can't reach that." Off-grid deployments are
unchanged — this is the property that matters most and it must be covered by a test.

### Failure handling

- Tool raises / times out -> feed `{"error": "..."}` back as the tool result; the model reports
  it could not reach the source. Never silently answer without data.
- Model requests an unknown tool name -> same error path.
- Pass 2 returns empty (think-leak class) -> existing empty-reply handling applies.
- No tool call on a live query -> answer as-is. Measured at zero misses across 40 trials, but
  that is not a guarantee of 0%; the reply is still honest because the prompt forbids inventing
  data.

## Latency budget

| Path | Today | v21 |
| --- | --- | --- |
| Knowledge / library query | ~2s | **unchanged** (single pass, no tool) |
| Live-data query | ~2s | 1.94s decide + 2.29s answer = **4.23s** |

Measured end-to-end with the real mesh system prompt. The reply came back 189 characters, plain
text, inside the 260-character budget — format compliance survives the tool round trip.

## Testing

Radio-free, following the existing `test_bridge_v*.py` pattern (ast-extract pure functions,
stub the network):

1. Geocode ranking — each row of the verified table above, plus the county-suffix strip and the
   no-match path.
2. `place` optional — tool schema marks `required: []`.
3. Offline -> no `tools` key in the request body.
4. Tool executor — unknown tool name, timeout, and empty-result paths all produce an error
   result rather than an exception.
5. Loop caps at one round.
6. Zip path still routes to zippopotam.
7. Reply hygiene — the shipped `SYSTEM_PROMPT` string contains neither `"no internet access"`
   nor `"Meridian"`, and contains the referral-ban and ASCII-only clauses. (A string assertion
   on the env value; the behavioral rates above are measured, not unit-testable.)
8. Existing 183 tests stay green. **`test_bridge_v17.py` and `test_bridge_v18.py` pin the banner
   version string** — both must be updated for the v21 bump or the suite fails.

## Deploy

Build on aibox from `~/mesh-ai-bridge-build` (the classifier blocks agent writes to
`/opt/mesh-ai-bridge`). Aaron pushes to ghcr and syncs `/opt`. Deploy via
`PUT /api/system/services/custom` with `force: true`, mutating **image and `SYSTEM_PROMPT`
only** — every other env entry carried verbatim from the GET, since omitted entries are deleted
on PUT. Guard the script to refuse the PUT if `ADMIN_NODES`, `MESH_TCP_HOST`, or `MESH_TCP_PORT`
are missing from the GET. Digest-verify the ghcr push with the OCI-index Accept header.

Verify live with an RF round trip from RZRM: ask the weather with no place named, confirm the
reply names a real resolved location and carries an ack.

## Non-goals

- Tool-calling for mesh status. `@ai` still cannot ping, scan, or read node state; the
  guardrail stands.
- Multi-round tool chains. One round is enough for weather and search.
- Replacing the v7 mesh-sensor weather. It stays as the off-grid-native source.
- MQTT, reranking (measured dead end on CPU), or any dashboard change.
