# Backfill Strategy

> Plan 18 deliverable 4. Authoritative reference for what counts as
> "backfill" in this codebase, what the framework does automatically,
> and what requires operator action.

## Two distinct concepts

The pipeline has two concepts that look similar but require different
handling:

1. **Normal re-runs** (automatic) — driven by `input_hash` mismatch
2. **Manual backfill** (operator-triggered) — driven by drift the daily
   verifier reports, or by an explicit decision to recompute

Backfill is **always manual**. Auto-backfill of bogus caches risks
expensive runaway re-runs (e.g., 1,000 simulated records × 5 agents × $0.01
= $50 in unexpected charges). The framework's job is to make backfill
safe and obvious, not to do it without consent.

## Normal re-runs (automatic)

When an agent's transitive `input_hash` changes during normal pipeline
operation, the framework re-runs the agent on its next tick. This is
the steady-state behavior, NOT backfill.

| # | Trigger | How handled |
|---|---|---|
| N1 | Agent prompt edited | Prompt content is hashed in `config_hash` → `input_hash` changes → pipeline auto-restarts on `crew_hash` change → next pass re-evals |
| N2 | Crew config changed (new agent, removed agent, new model) | Same as N1 |
| N3 | Parent agent re-ran with new content | Child's transitive `input_hash` changes (R1 Merkle DAG) → child re-runs naturally |
| N4 | Candidate input changed (resume re-extracted) | All eval agents' `input_hash` recomputes (txt/md hash flows in) → re-run |

These all use the same code path: `agents_needing_eval` returns the
agent → eval worker picks up the candidate → produces a new run at the
new path. No special "backfill mode" is needed.

## Manual backfill (operator-triggered)

When the daily integrity verifier reports drift that the framework
cannot self-heal, the operator decides what to do. Steps:

1. **Verifier reports**: `data_integrity_verifier` (P7 / F8) writes
   `glimpse-data/logs/data_integrity/{date}.jsonl` and surfaces a count on the
   status page banner.
2. **Operator inspects**: reads the log, identifies which candidates /
   crews / agents are stale.
3. **Operator runs a runbook script**: a small set of supported
   scripts in `scripts/backfill/` (NOT `tmp/rw/`), each with its own
   spec, tests, and guard rails.
4. **Operator monitors**: pipeline catches up; verifier confirms drift
   cleared on next daily run.

| # | Manual scenario | Runbook script |
|---|---|---|
| M1 | Stale state.yaml `input_hash` pointer for N candidates | `scripts/backfill/rebuild_index.py --crew=v2-default --dry-run` |
| M2 | Bogus cache in `.scatter_cache.msgpack` | `scripts/backfill/rebuild_msgpack.py --cache=scatter` |
| M3 | Force-rerun an agent (e.g., for testing a new prompt) | `scripts/backfill/force_reeval_agent.py --agent=detector-intern` |
| M4 | Typesense out of sync with state.yaml | `scripts/backfill/reindex_typesense.py --crew=v2-default` |
| M5 | Schema migration after a refactor | one-off plan-specific script in `scripts/backfill/migrations/` |

**Why manual?**
- Operator has context the framework lacks (cost budget, urgency,
  scope).
- Auto-backfill of a bogus cache could trigger expensive re-runs of
  thousands of candidates without warning.
- Seeing the drift first is a useful sanity check — if the verifier
  reports surprising drift, the right answer is sometimes "investigate
  the bug, don't re-run".

## One-shot scripts

Operational tooling lives in `tmp/ro/` (read-only / dry-run safe) and
`tmp/rw/` (state-changing). Both are gitignored — they're operator
artifacts, not part of the framework. Two notable plan-18 scripts:

- **`tmp/ro/audit_synth_data.py`** (P3.5 audit): walks every existing
  eval YAML and flags entries matching the silent-fix signatures
  (S1/S4/S6 from plan 18). Pure read; reports counts and samples.
- **`tmp/rw/force_rerun_synth_suspects.py`** (P3.5 recovery): clears
  the `input_hash` field on suspect entries via StateDB so the
  pipeline re-evaluates them with the new strict validator (P3 /
  F-extra). Snapshots before clearing; default `--dry-run`.
- **`tmp/ro/stamp_input_hash.py`** (P1 one-shot): walks every candidate
  and stamps the `input_hash` field on legacy provenance entries that
  have valid data but no transitive hash yet. Avoids the one-time
  re-eval cost when F1 first gates on input_hash. Idempotent.

These should be promoted to `scripts/backfill/` if they get used twice.
The convention: anything used more than once gets a spec, tests, and a
home in `scripts/`.

## What about `tmp/rw/`?

The current `tmp/rw/` directory has 38 ad-hoc scripts accumulated over
time, most of them backfill / cleanup recoveries from past incidents.
Plan 18 documents the intent to consolidate:

- The 13 backfill scripts get audited; useful ones promoted to
  `scripts/backfill/` with specs and tests; the rest archived.
- The 7 cleanup scripts mostly become unnecessary (no more "blocked"
  state, no more ghost ok flags after plan 18).
- The 7 operational scripts get reviewed against plans 15 + 17 + F7;
  survivors promoted to `scripts/`.
- New principle: **`tmp/rw/` is for one-off experiments only**. Anything
  used twice gets promoted, documented, and tested.

The metric of success: `tmp/rw/` should shrink from 38 → ≤25 within
the first week after plan 18 lands.

## Cost-bounded backfill

When a manual backfill scenario would re-run thousands of candidates
(e.g., a prompt edit), the framework cannot prevent the cost. Operator
should:

1. Estimate cost via the audit script (count affected candidates ×
   $0.005/eval).
2. If unacceptable, revert the change before pipeline restart, or
   run on a subset.
3. If acceptable, let the pipeline drain. Watch `/api/costs` for
   surprises.

A future enhancement (cost budget per crew per day with auto-throttle)
is documented as plan 18 deferred work and tracked separately.

## Reference

- Verifier: [execution-model.md](execution-model.md) R2, `src/agents/data_integrity_verifier.py`
- One-shot scripts: `tmp/ro/`, `tmp/rw/`
