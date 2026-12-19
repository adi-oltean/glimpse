# Screening Specification

## Two-Phase Flow

```
candidates → pre-screen (Sonnet, cheap) → screen (Opus, expensive) → eval
                  ↓ reject                    ↓ reject
               (skip screen)              (skip eval)
```

### Phase 1: Pre-Screen
- Model: Claude Sonnet (cheap, ~$0.016/candidate)
- Stage name: `pre-screen`
- Runs on ALL candidates with enrichment done
- Eliminates ~72% of candidates (validated: zero false negatives vs Opus)

### Phase 2: Full Screen
- Model: Claude Opus (expensive, ~$0.06/candidate)
- Stage name: `screen`
- Runs ONLY on candidates passing pre-screen (score ≥ reject_below)
- Final gate decision for eval eligibility

## Tier System

| Score | Tier | Action |
|-------|------|--------|
| ≥ 8.0 | top | Proceed to eval |
| ≥ 6.5 | above_average | Proceed to eval |
| ≥ 5.0 | average | Proceed to eval |
| ≥ 2.5 | below_average | **Rejected** |
| < 2.5 | flagged | **Rejected** |

`REJECT_TIERS = {below_average, flagged}`

## Score Combination

Crew config `screening.combine`:
- `threshold` (default): composite = min(agent_scores) — strictest agent wins
- `average`: composite = mean(agent_scores)

Crew config `screening.reject_below`: threshold score (default 5.0).

## Gate Decision

`get_work("screen", crew=crew)` checks `pre-screen.{crew}.ok` AND
`pre-screen.{crew}.tier` not in REJECT_TIERS.

`get_work("eval", crew=crew)` checks `screen.{crew}.ok` AND
`screen.{crew}.tier` not in REJECT_TIERS.

No global propagation — filtering is entirely in `get_work()`.

## Provenance

Stored in `state.yaml` at `pre-screen.{crew}` and `screen.{crew}`:
- crew_hash, tier, score, phase, at
- Per-agent: overall_score, scores dict, model, config_hash, job, jd_hash, job_yaml_hash

## Key Files

- `src/agents/screen.py` — screen_candidate(), run_screening()
- `src/state_db.py` — STAGE_DEPS, REJECT_TIERS, get_work() tier filtering
- `glimpse-config/agent-crews/v2-default.yaml` — screening config
