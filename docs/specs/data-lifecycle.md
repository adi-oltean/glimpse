# Data Lifecycle Specification

Cross-cutting reference for how candidate data flows from ingestion to UI.
Does not duplicate schema details (see [data-layout.md](data-layout.md)) or
endpoint details (see [statedb.md](statedb.md)).

## Data Flow Diagram

```
Greenhouse API
    │
    ▼
gh_sync ──► profile.yaml (read-only after sync)
    │               │
    ▼               ▼
state.yaml ◄── pipeline stages (via StateDB /update)
    │
    ├──► .state_cache.msgpack  (StateDB warm restart)
    │
    ├──► .scores_cache.msgpack (scatter plot, built by StateDB cold scan)
    │         │
    │         ▼
    │    .rankings_cache.msgpack (ranking stage reads scores, writes rankings)
    │
    └──► Typesense index (incremental_index compares index_hash)
              │
              ▼
         API ──► Frontend (search, scatter, detail, status)
```

**Write path**: state.yaml mutations go through StateDB's `/update`
endpoint. profile.yaml is written by gh_sync (initial) AND mutated by
two pipeline stages: `enrich` (sets schools/companies/skills/headline/
intern tag from extracted data) and `eval-{agent}` for `type: detector`
agents (appends the configured tag from a detector run, plan 17).
Concurrent writers to profile.yaml serialize via `with_profile_lock(cid)`
in `src/candidate_paths.py` (plan 18 F6); writes are atomic
(write-then-rename in `save_candidate_yaml`).

**Per-run object store** (plan 18 R7): agent runs land at
`glimpse-data/candidates/{cid}/evaluations/{crew}/{agent}/{input_hash}.yaml`.
Multiple input_hashes coexist as siblings in the agent's directory.
state.yaml stores the `input_hash` pointer per agent; the file is the
source of truth. See [provenance.md](provenance.md) for the schema.

## Banned Fields

The following fields are vestigial from a pre-crew design and must NEVER be
used. All scores and tiers are per-crew only.

| Location | Banned field | Reason |
|----------|-------------|--------|
| `profile.yaml` | `composite_score` | Vestigial global score. Always null/0. Per-crew scores live in state.yaml `eval.{crew}.score`. |
| `profile.yaml` | `tier` | Vestigial global tier. Always null/0. Per-crew tiers live in state.yaml `eval.{crew}.tier`. |
| Typesense schema | `composite_score` | Removed. Use per-crew collections (`candidates_v2_default`) with plain field names like `eval_score`, `screen_tier`. |
| Typesense schema | `tier` | Removed. Use per-crew collections with plain field names. |
| Frontend JS | `c.composite_score` | Never reference. Use `_crewScore` / `_crewTier` from the per-crew collection. |
| Frontend JS | `c.tier` | Never reference. Use `_crewScore` / `_crewTier` from the per-crew collection. |

If you encounter these fields in code, data, or configs, they are dead weight.
Do not read, write, or depend on them. File an issue to remove the reference.

## Global vs Per-Crew Fields

state.yaml fields split into two categories. See [data-layout.md](data-layout.md)
for the full schema.

| Scope | Fields | Written by |
|-------|--------|------------|
| Global | `txt` | text_extraction |
| Global | `md` | md_conversion |
| Global | `enrich` | enrichment |
| Global | `gh` | gh_sync |
| Global | `index_hash` | StateDB (recomputed on every `/update`) |
| Per-crew | `pre-screen.{crew}` | pre-screening stage |
| Per-crew | `screen.{crew}` | screening stage |
| Per-crew | `eval.{crew}` | eval agents + eval-composite |

**Rule**: Global fields are prerequisites shared across all crews. Per-crew
fields are isolated — changing crew config (prompts, models, agents) only
invalidates that crew's results. See [pipeline.md](pipeline.md) for
stage dependencies and [screening.md](screening.md) for gate logic.

## Cache Layer

Three msgpack caches live in `glimpse-data/`. All are derived data — safe to
delete (rebuilt automatically or on next cycle).

| Cache | File | Built by | Trigger | Contents |
|-------|------|----------|---------|----------|
| State | `.state_cache.msgpack` | StateDB | Flush on dirty (periodic + shutdown) | Full state.yaml for every candidate |
| Scores | `.scores_cache.msgpack` | StateDB scatter endpoint (cold scan) | First `/scatter` call after restart if missing | Per-agent scores keyed by candidate ID |
| Rankings | `.rankings_cache.msgpack` | ranking stage | Every 300s cycle | wa_score, lx_survival, pa_layer, pa_front per candidate |

**State cache lifecycle**:
1. StateDB starts → checks for `.state_cache.msgpack`
2. If present: load (~100ms), spot-check against disk, trust as authoritative
3. If missing/corrupt: full YAML scan (~20s), then save cache
4. On each `/update`: candidate marked dirty → cache flushed periodically

**Scores cache lifecycle**:
1. StateDB `/scatter` called → loads `.scores_cache.msgpack` if present
2. If missing: cold scan reads eval provenance from in-memory state, saves cache
3. Ranking stage reads scores cache → computes rankings → writes `.rankings_cache.msgpack`
4. StateDB `/scatter` merges scores + rankings into response

**Deletion rules** (see [statedb.md](statedb.md) operations section):
- Delete `.state_cache.msgpack` after any direct disk edit to state.yaml
- Delete `.scores_cache.msgpack` to force score rescan on next scatter call
- Delete `.rankings_cache.msgpack` to force ranking recomputation

## Typesense Indexing

The indexing stage (`src.search.incremental_index`) runs every 60s. See
[pipeline.md](pipeline.md) for stage config.

**Change detection**: Each candidate's `index_hash` in state.yaml is compared
against the `index_hash` stored in the Typesense document. Mismatch triggers
re-index. The hash is recomputed by StateDB on every `/update` call — it
covers all state.yaml fields except volatile timestamps.

**Document construction**: The indexer reads profile.yaml + state.yaml and
builds a Typesense document with:
- Static fields: id, name, email, company, title, tags
- Per-crew dynamic fields: `score_{crew}_{stage}` (float), `tier_{crew}_{stage}` (facet string)
- Resume text: searchable_text, resume_text
- Metadata: index_hash, applied_at, rejected_at

**Dynamic field pattern**: Typesense schema uses regex fields `score_.*` and
`tier_.*` to accept any crew/stage combination without schema migration.

## State Mutations Timeline

Example: candidate 1007 from first sync to fully evaluated.

```
Time  Stage              state.yaml mutation
─────────────────────────────────────────────────────────
T+0   gh_sync            profile.yaml created, state.yaml = {}
T+1   text_extraction    txt: {ok: true, hash: "02eda016"}
T+2   md_conversion      md: {ok: true, hash: "2a702f5a"}
T+2   enrichment         enrich: {ok: true, at: ...}
      (txt+enrich done → pre-screen eligible)
T+3   pre-screen         pre-screen.v2-default: {ok: true, tier: above_average, score: 7.4, ...}
      (tier not in REJECT_TIERS → screen eligible)
T+4   screen             screen.v2-default: {ok: true, tier: average, score: 5.75, ...}
      (tier not in REJECT_TIERS → eval eligible)
T+5   eval-advocate-*    eval.v2-default.agents.advocate-education: {config_hash, scores, ...}
T+5   eval-advocate-*    eval.v2-default.agents.advocate-projects: {config_hash, scores, ...}
T+6   eval-composite     eval.v2-default: {ok: true, score: 6.2, tier: above_average}
      (state.yaml ONLY — no profile.yaml write)
T+7   ranking            (no state.yaml change — writes .rankings_cache.msgpack)
T+8   indexing            (no state.yaml change — pushes to Typesense)
```

Each `/update` call also recomputes `index_hash`. Stages T+1 and T+2 can
run concurrently (enrichment depends on txt, not md). See
[pipeline.md](pipeline.md) stage dependencies.

**Rejected at pre-screen** (tier=below_average): Pipeline stops at T+3.
`get_work("screen")` skips this candidate. No screen/eval state written.

**Config change re-eval**: If an agent's prompt changes (config_hash differs),
`agents_needing_eval()` returns that agent. Only stale agents re-run — others
keep existing provenance. See [evaluation.md](evaluation.md).

## Sanitization Rules

When removing or resetting state (e.g., during migration), follow these rules.
All edits require StateDB stopped — see [statedb.md](statedb.md) safe
migration procedure.

| Field | Safe to delete? | Notes |
|-------|----------------|-------|
| `txt`, `md`, `enrich` | Yes, with cache delete | Re-derived from source files on next pipeline cycle |
| `pre-screen.{crew}` | Yes | Re-derived on next pre-screen cycle |
| `screen.{crew}` | Yes | Re-derived on next screen cycle |
| `eval.{crew}` | Careful | Delete state key, but keep eval YAML files on disk (provenance) |
| `eval.{crew}.agents.{agent}` | Yes | Agent re-runs if missing from provenance |
| `gh` | No | Only gh_sync writes this; manual edits lose sync state |
| `index_hash` | Yes | Recomputed on next `/update`; forces re-index |
| Entire state.yaml | Yes, with cache delete | Full re-derivation from pipeline (slow) |

**After any disk edit**:
1. Delete `.state_cache.msgpack` (stale)
2. Delete `.scores_cache.msgpack` if eval fields changed
3. Restart StateDB (cold load from YAML)

**Never delete**:
- `glimpse-data/candidates/{id}/evaluations/` — old crew eval files are provenance
- `profile.yaml` — only gh_sync should create/update
- `.backoff` file while pipeline is running

## Derived Data Dependency Graph

When a state.yaml field changes, what downstream artifacts become stale?

```
state.yaml field changed
    │
    ├──► index_hash (auto-recomputed by StateDB on /update)
    │        │
    │        └──► Typesense doc (re-indexed when hash mismatch detected)
    │
    ├──► .state_cache.msgpack (auto-flushed by StateDB periodic flush)
    │
    ├──► eval provenance fields changed?
    │        │ yes
    │        ├──► .scores_cache.msgpack (stale — rebuilt on next cold scatter)
    │        │        │
    │        │        └──► .rankings_cache.msgpack (stale — rebuilt next ranking cycle)
    │        │                  │
    │        │                  └──► /scatter API response (stale until caches rebuilt)
    │        │
    │        └──► (no profile.yaml dependency — eval results stay in state.yaml only)
    │
    └──► screening tier changed?
             │ yes
             └──► downstream stage eligibility (get_work gate decisions)
                  Candidates may become eligible or ineligible for screen/eval.
```

**Staleness resolution**: All caches self-heal through normal pipeline
operation. No manual intervention needed unless you edited state.yaml on disk
(which requires the full migration procedure from [statedb.md](statedb.md)).
