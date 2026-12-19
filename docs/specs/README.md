# Glimpse — System Specifications

Authoritative specs for the Glimpse candidate evaluation system. Consult these
before adding, removing, or modifying any component.

| Spec | Covers |
|------|--------|
| **[execution-model.md](execution-model.md)** | **THE CONTRACT.** The 10 rules from plan 18. Read first before any change to state/eval/pipeline code. |
| [provenance.md](provenance.md) | Per-run object store layout, state.yaml index schema, transitive input_hash formula |
| [backfill.md](backfill.md) | Normal re-runs vs manual backfill, runbook scripts, cost-bounded recovery |
| [parallelism.md](parallelism.md) | Cross-stage threads, per-agent workers, lease-based allocation, pause/kill semantics |
| [pipeline.md](pipeline.md) | Pipeline stages, dependencies, execution model, stop/pause |
| [statedb.md](statedb.md) | StateDB architecture, endpoints, caching, log protocol, operations |
| [agents.md](agents.md) | Agent crews, config hashing, prompts, model selection |
| [data-layout.md](data-layout.md) | Per-candidate files, state.yaml schema, provenance |
| [screening.md](screening.md) | Two-phase screening, tier system, gate decisions |
| [evaluation.md](evaluation.md) | Eval agents, composite scoring, score flow, ranking |
| [data-lifecycle.md](data-lifecycle.md) | End-to-end data flow, caches, indexing, staleness, sanitization |
| [ui.md](ui.md) | UI data requirements, status page, detail page |
| [how-to.md](how-to.md) | Step-by-step: add stage, add agent, change prompt, A/B test, migrate |

## When to consult

- **Adding a new pipeline stage**: pipeline.md (deps, STAGES list), statedb.md (endpoints, DISPLAY_NAMES), data-layout.md (state.yaml schema)
- **Adding a new agent**: agents.md (crew config, hashing), evaluation.md (score flow)
- **Changing screening logic**: screening.md (phases, tiers, gate), pipeline.md (stage deps)
- **Modifying state schema**: data-layout.md (provenance), statedb.md (operations guide for safe migration)
- **Changing models or prompts**: agents.md (config hash includes prompt + model)
