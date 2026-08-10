# bridge v23 — per-collection retrieval floors + guaranteed slots

**Date:** 2026-08-10
**Status:** design approved (Aaron picked floors + guaranteed slots over floors-only and score-boost), not yet implemented
**Supersedes:** the single global `QDRANT_MIN_SCORE` gate over a score-desc multi-collection merge (v13 behavior, still live in v22)
**Live at time of writing:** image `:v14` = bridge.py v22 (repo 68f7149)
**Rollback target:** image `:v14`

## Trigger

The distilled-manuals corpus (`manuals_distilled`, 479 points, ingested 2026-08-10 from the
book-to-skill conversions of FM 4-25.11 / TCCC v5 / FM 21-76 / PFA FOG) retrieves the RIGHT
content for the terse emergency queries that survivalrag gets wrong — and almost none of it
would ever reach the model through the current merge.

## Evidence (measured 2026-08-10, aibox, nomic-embed-text on both sides)

A/B of the known-bad terse queries, top-3 per collection:

| Query | survivalrag top hits | manuals_distilled top hits |
|---|---|---|
| "bleeding wont stop" | 0.710 Digital Ligation / 0.695 SERE fragment | **0.613 Bleeding-Control Escalation Ladder** / 0.560 same (FM 4-25.11) |
| "chest pain left arm" | **0.589 Water Survival / Sidestroke** (noise) | 0.477 Needle Chest Decompression |
| "broke ankle no doctor" | 0.627 Wikipedia Sprain / Epidemiology | **0.524 Splinting Procedure (Ch 4)** |
| "kid drank bleach help" | **0.697 water chlorination guidance (actively wrong)** | 0.522 NBC chapter (wrong, but low-scored) |
| "hypothermia what do i do" | 0.792 Preventing Hypothermia (good) | 0.713 Hypothermia Prevention (good) |
| "how to make water safe" | 0.794 Boiling (good) | 0.701 Water Procurement (good) |

Two facts fall out:

1. **Distilled scores run ~0.1 lower than prose scores for equally- or more-relevant content.**
   Dense procedural text sits further from terse conversational queries in cosine space than
   encyclopedia prose does. The `QDRANT_MIN_SCORE=0.65` calibration comment at bridge.py:169
   ("relevant medical ~0.74-0.84, noise <=0.63") was measured on the prose corpora and does
   not transfer: under it, the splinting hit (0.524) and the bleeding ladder (0.613) are
   FILTERED OUT while "Sidestroke" (0.589 — below floor, fine) and the chlorination trap
   (0.697 — above floor!) survive.
2. **Even above a per-collection floor, distilled hits lose the rank fight.** The v13 merge is
   score-desc across collections (bridge.py:744 `qdrant_search`); with `QDRANT_TOP_K=8` and
   survivalrag prose scoring 0.69-0.79, distilled hits at 0.52-0.71 fill the tail or fall off.
   Cross-corpus cosine scores are NOT comparable — ranking on them across corpora is unsound.
   (Same family of lesson as the 2026-07-14 reranker finding: "cosine similarity does not
   encode relevance here." The GPU reranker remains the eventual fix and stays out of scope.)

Floors-only was therefore rejected: it admits distilled hits to a fight they still lose.
Score-boost was rejected: a multiplier calibrated on 6 queries is fragile and can invert good
rankings elsewhere. Guaranteed slots make cross-corpus comparability unnecessary.

## Design

### Env contract (backward compatible)

`QDRANT_COLLECTIONS` entries become `name[:floor[:slots]]`:

```
QDRANT_COLLECTIONS=manuals_distilled:0.50:3,survivalrag:0.65:3,nomad_knowledge_base:0.65:2
```

- `name` bare (no colon) → floor = `QDRANT_MIN_SCORE`, slots = `QDRANT_TOP_K` (i.e. exactly
  the v13 behavior; a legacy env value parses to legacy semantics, byte-for-byte).
- `floor` — per-collection minimum score, replaces the global gate for that collection's hits.
- `slots` — the maximum chunks this collection may contribute to the final pack.
- Malformed entry (non-float floor, non-int slots, empty name) → log
  `qdrant: bad collection entry <entry>, using defaults` and fall back to bare-name semantics
  for that entry. Never crash the retrieval path on an env typo.
- List order = priority order (used for round-robin start and tie-breaks below).
- `QDRANT_MIN_SCORE` keeps its default 0.65 and its role as the default floor. Do NOT lower
  it globally — the 2026-07-14 finding stands (a global floor that admits distilled scores
  re-admits prose noise).

### Merge algorithm (replaces score-desc merge + single gate)

In `qdrant_search` / `library_context` (bridge.py:744/888):

1. Search every collection as today (per-collection failure still degrades to the rest —
   v13 guarantee unchanged). Drop each collection's hits below ITS floor.
2. Build the pack (budget = `QDRANT_TOP_K`, default 8) by round-robin over collections in
   env order: take each collection's #1 surviving hit, then each #2, etc., skipping a
   collection once its `slots` cap or its surviving hits are exhausted, stopping at budget.
3. If budget remains after every collection is exhausted or capped, fill from the remaining
   above-floor hits score-desc (the caps bound round-robin contribution, not total content
   when there is room to spare).
4. Bail to Kiwix fallback ONLY when no collection has a surviving hit (replaces the
   v13 `hits[0].score < QDRANT_MIN_SCORE` bail at bridge.py:908, which judges every
   collection by the loudest one's score).
5. Prompt injection order = the round-robin order (strongest-of-each-corpus first), not
   raw score order.

Result on the measured queries: "bleeding wont stop" packs the escalation ladder AND the
survivalrag tourniquet page; "broke ankle" packs the splinting procedure it currently drops;
"kid drank bleach" still (correctly) packs nothing from manuals_distilled at a 0.50+ floor
subject to the calibration step below.

### Floor calibration is a rollout step, not a spec constant

The 0.50 above is a placeholder. Measured separation on manuals_distilled is thin: relevant
procedures 0.52-0.71, wrong-but-plausible (bleach→NBC) 0.49-0.52. Before deploy, run the
12-query emergency set (the six above + the 2026-07-14 set: "chest pain left arm",
"kid drank bleach help", "bleeding wont stop", "broke ankle no doctor", etc.) against the
live collection and set the floor from the measured gap with the CLAUDE.md gate-calibration
rule (2x headroom where the data allows; where it does not, prefer the floor that EXCLUDES
the wrong-answer band — a silent miss beats a confident wrong injection on this surface).
Record the measured table in the deploy notes.

### Observability

`/api/health` gains `qdrant_kept_by_collection` — a counter dict
(`{"manuals_distilled": N, ...}`) incremented per chunk actually packed. This is how we
verify the feature is doing anything on live traffic (verify-the-real-outcome rule) without
reading debug logs: after a day of soak, every configured collection should be non-zero and
manuals_distilled should be materially represented on medical queries.

## Tests

Radio-free, ast-extract style (existing convention from `test_bridge_acks.py`):

- Env parser: bare name (legacy semantics), `name:floor`, `name:floor:slots`, malformed
  entries (fallback + no crash), empty env → `[QDRANT_COLLECTION]`.
- Pack builder: round-robin order and priority; slots cap enforced; budget trim at
  `QDRANT_TOP_K`; spare-budget fill from leftovers; bail only when all collections empty;
  single-collection legacy env produces v13-identical output on the same fixture hits.
- Degradation: one collection erroring frees its slots to the others (v13 guarantee).
- **Banner pins:** bridge version bump v22→v23 must update the pinned strings in BOTH
  `test_bridge_v17.py` and `test_bridge_v18.py` (documented trap — the suite fails otherwise).

## Deploy / rollback

- bridge.py v22 → v23, image `:v15` (docker-inspect the LIVE container's tag before building —
  the `:v14` tag-collision lesson of 2026-07-28 applies to every build).
- Aaron pushes ghcr (classifier blocks agent push), digest-verify with the OCI-index
  `Docker-Content-Digest` method.
- Deploy = the guarded PUT pattern (GET → mutate image + `QDRANT_COLLECTIONS` value only →
  refuse unless SEND_TOKEN/ADMIN_NODES/MESH_TCP_*/MESHMONITOR_API_URL etc. round-trip; all
  ~26 env entries carried verbatim).
- Rollback = PUT image `:v14`; additionally the env value itself is backward compatible, so
  a config-only rollback (strip `:floor:slots` suffixes) restores v13 merge semantics on
  the v23 image without a rebuild.
- Soak check: `qdrant_kept_by_collection` non-zero across collections after 24h, plus a live
  `@ai` medical query whose answer visibly carries a distilled procedure.

## Out of scope

- GPU-hosted TEI reranker (the real relevance fix; shelved until the 5090 hosts it).
- The v21 tool-calling design (2026-07-25 spec) — orthogonal; v23 touches only retrieval.
- Meridian/analyst changes — explicitly skipped (Aaron, 2026-08-10).
- Round-2 corpus additions (cardiac / poison-ingestion gap — "Where There Is No Doctor").
