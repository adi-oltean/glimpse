# Agent Crew Specification

## Crew Config

Lives in `glimpse-config/agent-crews/{name}.yaml`. Lists agent names (loaded from
`glimpse-config/agents/{name}.yaml` at runtime), screening config, ranking weights.

```yaml
name: v2-default
model: claude-sonnet-4-20250514           # default model for all agents
agent_models:                              # per-agent model overrides
  advocate-work-history: claude-opus-4-20250514
screening:
  agents: [screener-fit]                   # which agents run in screening
  combine: threshold                       # threshold | average
  reject_below: 5.0
  phases:                                  # two-phase screening
    - name: pre-screen
      model: claude-sonnet-4-20250514
      reject_below: 5.0
    - name: full-screen
      model: claude-opus-4-20250514
      reject_below: 5.0
agents:                                    # list of agent names
  - advocate-education
  - advocate-projects
  - advocate-work-history
  - detector-intern
  - screener-fit
  - screener-quality
ranking:
  agent_weights: {advocate-work-history: 0.3, ...}
```

## Agent Config

Lives in `glimpse-config/agents/{name}.yaml`. Contains metadata + dimension definitions.
Prompt is in a separate file referenced by `prompt_path`.

```yaml
name: screener-fit
type: adversarial
layer: L1
prompt_path: agents/screener-fit.prompt.md
scoring:
  dimensions:
    - name: skills_match
      weight: 0.35
      description: ...
```

## Prompt Files

Lives in `glimpse-config/agents/{name}.prompt.md`. Plain markdown with placeholders:
- `{job_category}` — "software", "EE", etc.
- `{job_requirements}` — full JD from `.md` file or structured requirements
- `{dimensions}` — scoring dimensions from agent config
- `{red_flags}` — red flag list from agent config

Loaded by `build_agent_prompt()` in `src/agents/runner.py`.

## Config Hashing

`config_hash(config, blind=True, model="")` → 8-char MD5 of:
- Agent config dict (dimensions, weights)
- Prompt file content (loaded from `prompt_path`)
- Blind flag
- Model name

**Changing any of these changes the hash → triggers re-evaluation.**

`crew_hash()` → 8-char MD5 of (crew name + all agent hashes + screening config + ranking config).

## Model Selection

`model_for_agent(agent_name)` checks:
1. `agent_models.{agent_name}` (per-agent override) — highest priority
2. `model` (crew default)
3. Falls back to Sonnet if neither set

## Agent Assignment

- `screen_agent_names()` → agents listed in `screening.agents`
- `eval_agent_names()` → all agents NOT in screening

No agent runs in both screening and eval. Screening scores are copied into
eval provenance by `eval-composite` for a unified view.

## Crew Forking

`fork_agent_crew(source, new_name, model=..., agent_overrides=...)`:
- Copies agents, ranking, screening from source
- Overrides specified fields
- Parent reference preserved
- Agents with identical config+model have same hash → results reusable

## Key Files

- `src/agent_crews.py` — AgentCrew class, hashing, forking
- `src/agents/runner.py` — build_agent_prompt(), run_agent_on_candidate()
- `glimpse-config/agents/` — agent YAML configs + prompt .md files
- `glimpse-config/agent-crews/` — crew YAML configs
