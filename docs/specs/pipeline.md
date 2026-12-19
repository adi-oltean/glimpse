# Pipeline Specification

## Stages

All stages run **concurrently as threads**. No sequential orchestration — each stage
independently checks prerequisites via `STAGE_DEPS` and processes ready candidates.

| Stage | Command | Workers | Interval | Purpose |
|-------|---------|---------|----------|---------|
| gh_sync | `src.greenhouse.sync` | 1 | 900s | Sync candidates from Greenhouse |
| jd_sync | `scripts/sync_job_descriptions.py` | 1 | 3600s | Sync job descriptions from GH Harvest API |
| text_extraction | `src.agents.text_extract` | 1 | 30s | PDF/DOCX → plain text |
| md_conversion | `src.agents.batch_md` | 1 | 30s | Plain text → Markdown (LLM) |
| enrichment | `src.agents.enrich` | 1 | 30s | Extract skills, schools, companies (LLM) |
| pre-screening | `src.agents.screen --phase pre-screen` | 1 | 30s | Cheap Sonnet screening |
| screening | `src.agents.screen --phase screen` | 1 | 30s | Opus screening (passes only) |
| eval-{agent} | `src.agents.eval_agent --agent {name}` | 2 | 30s | Per-agent evaluation (LLM) |
| eval-composite | `src.agents.eval_composite` | 1 | 30s | Aggregate scores, set tier |
| ranking | `src.ranking_stage` | 1 | 300s | Weighted avg, lexicase, Pareto |
| indexing | `src.search.incremental_index` | 1 | 60s | Update Typesense search index |
| consistency | `scripts/check_consistency.py` | 1 | 300s | Fix stale errors, clear empty files |

## Stage Dependencies

```
txt: []
md: [txt]
enrich: [txt]
pre-screen: [enrich]
screen: [pre-screen]       # only candidates passing pre-screen
eval: [screen, md]         # only candidates passing screen
```

Defined in `src/state_db.py::STAGE_DEPS`. Reverse graph in `STAGE_DEPENDENTS`.

## Execution Model

Each stage runs in a loop:
1. Call `get_work(stage, crew=crew_name)` to find ready candidates
2. Process batch (eval stages use `allocate_work()` for dedup across workers)
3. Call `update(cid, stage, ok=True, ...)` on success
4. Call `log_activity(stage, cid, duration_ms=..., cost=...)` for telemetry
5. Sleep 30s (or configured interval), retry

Stages never exit. Only `.stop` file stops a stage.

## Work Allocation (eval stages)

Eval stages run multiple workers per agent. To prevent duplicate work:
- Worker calls `allocate_work(stage_name, limit=5, work_stage="eval", crew=crew)`
- StateDB returns non-overlapping batch, tracks allocation with TTL (300s)
- Worker processes batch, calls `deallocate_work()` for each completed candidate
- Stale allocations (worker crash) auto-expire after TTL

## Adding a New Stage

1. Add to `STAGE_DEPS` in `src/state_db.py`
2. Add to `STAGES` list in `src/state_db.py`
3. Add to `DISPLAY_NAMES` in `src/state_db.py`
4. Add to `stage_names` in `src/api/main.py::status()` endpoint
5. Add to `stageOrder` in `frontend/status.html`
6. Add to `stageNames` in `frontend/static/app.js::renderPipelineState()`
7. Add to pipeline stage list in `frontend/static/app.js::renderDetail()` pipeline-state section
8. Add stage command to `scripts/run_pipeline.py::_build_stages()`
9. Write the stage runner module

## Crew Parameter

Pipeline accepts `--crew` flag (default: `v2-default`). Passed to screening and
eval stages. All crew-aware stages use crew-specific provenance:
`screen.{crew}.ok`, `eval.{crew}.agents`.

## Stop & Pause

Control files in `glimpse-data/`. Checked at top of each candidate loop.

### Stop

```bash
touch glimpse-data/.stop               # stop everything
touch glimpse-data/.stop.screening     # stop one stage
rm glimpse-data/.stop*                 # resume all
```

Global `.stop` overrides per-stage stops. Stage finishes current candidate then exits.

### Pause

```bash
touch glimpse-data/.pause.screening.after_3002   # pause at boundary
rm glimpse-data/.pause*                                  # resume
```

Processes candidates up to boundary ID then idles. Candidates ordered by ascending GH ID (≈ temporal order).

### Priority

Stop > Pause > Normal. `src/shutdown.py` provides:
- `should_stop(stage)` — checks `.stop` and `.stop.{stage}`
- `is_paused(stage, candidate_id)` — checks `.pause.{stage}.after_*`
- `request_stop(reason)` — creates stop file programmatically
- `clear_stop()` / `clear_pause()` — removes control files

## Key Files

- `scripts/run_pipeline.py` — stage definitions, threading
- `src/state_db.py` — STAGES, STAGE_DEPS, get_work, allocate_work
- `src/shutdown.py` — .stop file handling, SIGTERM, pause boundaries
