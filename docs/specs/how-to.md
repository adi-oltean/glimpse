# How-To Guide: Common Operations

Step-by-step procedures for common tasks. Cross-references other specs.

## Add a New Pipeline Stage

1. **Define the stage runner** — new module in `src/agents/` or `src/`
2. **Add to STAGE_DEPS** — `src/state_db.py`, declare prerequisites
3. **Add to STAGES** — `src/state_db.py`, list of all stages
4. **Add to DISPLAY_NAMES** — `src/state_db.py`, maps stage → log dir name
5. **Add to pipeline** — `scripts/run_pipeline.py::_build_stages()`
6. **Add to API** — `src/api/main.py::status()` stage_names list
7. **Add to status page** — `frontend/status.html` stageOrder array
8. **Add to detail page** — `frontend/static/app.js` stageNames + renderPipelineState
9. **Add to pipeline-state API** — `src/api/main.py::get_candidate_pipeline_state()`
10. **Run stage name consistency test** — `pytest tests/test_stage_names.py`

See: [pipeline.md](pipeline.md), [statedb.md](statedb.md)

## Add a New Agent

1. **Create agent config** — `glimpse-config/agents/{name}.yaml` (metadata, dimensions)
2. **Create prompt file** — `glimpse-config/agents/{name}.prompt.md`
3. **Add to crew** — `glimpse-config/agent-crews/v2-default.yaml` agents list
4. **Decide: screening or eval** — add to `screening.agents` list (screening) or leave in main agents list (eval)
5. **Pipeline auto-discovers** — `_build_stages()` reads crew agents list, creates eval-{name} stage
6. **No code change needed** unless agent has special behavior

See: [agents.md](agents.md), [evaluation.md](evaluation.md)

## Change a Prompt

1. **Edit the .prompt.md file** — `glimpse-config/agents/{name}.prompt.md`
2. **No restart needed** — prompts loaded from disk on each run
3. **Config hash changes automatically** — hash includes prompt content
4. **`agents_needing_eval()`** detects stale hash → pipeline re-evaluates
5. **Commit** the prompt file to glimpse-config repo

See: [agents.md](agents.md)

## Switch Screening Config

1. **Edit crew YAML** — `glimpse-config/agent-crews/v2-default.yaml`
   - `screening.reject_below`: change threshold
   - `screening.agents`: add/remove screening agents
   - `screening.combine`: threshold vs average
2. **No restart needed** — crew config loaded from disk on each run
3. **To re-screen existing candidates**: use backoff API or stop pipeline,
   clear `pre-screen`/`screen` state, restart

See: [screening.md](screening.md)

## A/B Test a Model Change

1. **Fork crew** — `fork_agent_crew("v2-default", "v2-opus", model="opus")`
   or create YAML manually
2. **Backfill unchanged agents** — copy eval files from source crew for
   agents whose config+model didn't change (see `tmp/rw/backfill_unchanged_agents.py`)
3. **Run second pipeline** — `python scripts/run_pipeline.py --crew v2-opus`
4. **Compare** — both crews' results coexist in state.yaml under different keys
5. **Archive loser** — `archive_agent_crew("v2-opus")`

See: [agents.md](agents.md)

## Test Config Changes Before Deploying

1. **Run stage name consistency test** — `pytest tests/test_stage_names.py`
2. **Run crew loading test** — `pytest tests/test_crew_loading.py`
3. **Run screening flow test** — `pytest tests/test_screening_flow.py`
4. **Run one candidate through the changed stage** — use the standalone runner
   (e.g., `python -m src.agents.screen --set v2-default --phase pre-screen --limit 1`)
5. **Check provenance** — verify state.yaml has correct crew_hash, config_hash, model, jd_hash
6. **Run e2e test** — `pytest tests/test_pipeline_e2e.py -v -s`

## Safe Data Migration

1. **Backoff candidates** — `POST /backoff {candidate_ids, persistent: true}`
2. **Edit state.yaml on disk** — StateDB won't touch these candidates
3. **Release** — `POST /backoff/release {candidate_ids}`
4. **StateDB reloads from disk** — candidates re-enter work queues with new state

Or if StateDB is not running:
1. **Stop all services** (pipeline → web → StateDB)
2. **Edit state.yaml files**
3. **Delete `.state_cache.msgpack`**
4. **Start services** (StateDB → web → pipeline)

See: [statedb.md](statedb.md)

## Monitor Costs

1. **Usage logs** — `glimpse-data/logs/usage/{date}.jsonl` (ground truth, per-call)
2. **Cost summary** — `python tmp/rw/backfill_costs.py` generates `glimpse-data/.cost_summary.json`
3. **Status page** — shows total cost in header
4. **Per-agent costs** — `python tmp/ro/cost_clean.py` for detailed breakdown
