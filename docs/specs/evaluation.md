# Evaluation Specification

## Agent Execution

Each eval agent runs as a separate pipeline stage with up to 2 workers.
Workers allocate non-overlapping batches via StateDB.

### Agent Types (v2-default)

| Agent | Type | Model | Purpose |
|-------|------|-------|---------|
| advocate-education | advocate | Sonnet | Education quality, top schools |
| advocate-projects | advocate | Sonnet | Project depth, technical complexity |
| advocate-work-history | advocate | **Opus** | Company signals, tenure, achievement |
| detector-intern | detector | Sonnet | Student/intern detection |
| screener-quality | adversarial | Sonnet | Resume quality, BS detection |
| screener-fit | screening | Sonnet/Opus | Runs in screening only, NOT in eval |

### Staleness Detection

`agents_needing_eval(cid, agent_names, current_hashes, crew)`:
- Compares stored `config_hash` in provenance vs current hash
- Agent needs re-eval if: not in provenance, or hash differs
- Config hash includes: agent config + prompt content + model
- Prompt change → hash change → automatic re-eval

### Work Flow

```
eval_agent.py:
1. allocate_work(stage_name, limit=5, work_stage="eval", crew=crew)
2. For each candidate:
   a. Skip if agent is a screening agent (screen_agent_names())
   b. Skip if agent already evaluated (has_eval())
   c. Load candidate, resume, job config
   d. run_agent_on_candidate(config, candidate, job_config=jc, model=crew_model)
   e. save_eval_for_set(evaluation, crew) → writes YAML to evaluations/{crew}/
   f. Store provenance in StateDB: eval.{crew}.agents.{agent} = {hash, scores, model, ...}
3. deallocate_work()
```

## Composite Scoring

`eval_composite.py` — runs after all eval agents complete for a candidate.

1. Check `agents_needing_eval()` returns empty (all done)
2. Copy screening scores into eval provenance (`source: screen`)
3. Compute weighted average: `Σ(agent_overall_score × weight) / Σ(weights)`
4. Map score → tier (same thresholds as screening)
5. Update profile.yaml: composite_score, tier
6. Mark eval done: `eval.{crew}.ok = True`

Weights from `ranking.agent_weights` in crew config.

## Score Flow

```
eval agents → per-agent YAML files + StateDB provenance
                    ↓
eval-composite → composite_score + tier in profile.yaml
                    ↓
ranking stage → weighted_average, lexicase, pareto in .rankings_cache.msgpack
                    ↓
StateDB scatter → merged scores + rankings for UI
```

## Evaluation YAML Structure

```yaml
candidate_id: 1002
agent_name: advocate-projects
agent_type: advocate
layer: L1
blind: true
scores:
  technical_difficulty: 3.0
  completeness: 3.5
  relevance: 4.0
  originality: 2.5
overall_score: 3.3
justifications:
  technical_difficulty: "..."
  ...
red_flags: ["No GitHub links", ...]
key_strengths: ["Strong Python", ...]
brief: "2-3 sentence advocacy argument"
evaluated_at: ISO8601
```

## Dimension Enforcement

`build_agent_prompt()` lists exact JSON keys in the response template.
`_validate_agent_output()` drops extra dimensions, fills missing with 5.0.
Prevents LLM from inventing dimension names.

## Key Files

- `src/agents/eval_agent.py` — per-agent worker
- `src/agents/eval_composite.py` — composite scoring
- `src/agents/evaluate.py` — save_eval_for_set(), get_job_config_for_candidate()
- `src/agents/runner.py` — build_agent_prompt(), run_agent_on_candidate(), _validate_agent_output()
- `src/eval_reader.py` — load_evaluations(), load_scores(), has_eval(), agents_needing_eval()
- `src/ranking.py` — load_candidate_scores(), weighted/lexicase/pareto ranking
