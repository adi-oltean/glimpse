# Provenance Schema

> Authoritative schema for the per-run object store and the state.yaml
> index. Plan 18 R5 / R7. See [execution-model.md](execution-model.md)
> for the rules; this file is the data layout reference.

## Two-tier storage

| Tier | Path | Mutability | Purpose |
|---|---|---|---|
| **Object store** (truth) | `glimpse-data/candidates/{cid}/evaluations/{crew}/{agent}/{input_hash}.yaml` | Immutable, append-only (multiple input_hashes coexist) | Source of truth for one agent run |
| **Index** (cache) | `glimpse-data/candidates/{cid}/state.yaml::eval.{crew}.agents.{agent}.input_hash` | Mutable pointer | Fast lookup; verifier rebuilds on drift |
| **Legacy** (forensic) | `glimpse-data/candidates/{cid}/evaluations/{crew}/{agent}_{config_hash}.yaml` | Frozen | Pre-plan-18 layout, never deleted |

## Object file schema

`evaluations/{crew}/{agent}/{input_hash}.yaml`:

```yaml
candidate_id: 1001
agent_name: advocate-projects
agent_type: scorer            # scorer | detector | aggregator (future)
layer: L1
blind: true
scores:
  technical_depth: 8.0
  ownership: 7.5
overall_score: 7.75
justifications:
  technical_depth: "Demonstrates X via Y..."
  ownership: "Led the Z initiative..."
red_flags: []
key_strengths: ["a", "b"]
brief: "Short summary."
evaluated_at: '2026-04-07T08:19:38.108929+00:00'
```

For detector agents (plan 17), additional fields:

```yaml
agent_type: detector
extracted_data:
  detected: true
  confidence: high
  reason: "Expected graduation May 2027"
```

For future aggregator agents (plan 18 R7, P9):

```yaml
agent_type: aggregator
agent_name: composite-weighted-mean
aggregation: weighted_average
parent_input_hashes:
  advocate-projects: x1y2
  screener-quality: q3q4
  ...
overall_score: 7.42
tier: above_average
```

## State.yaml index schema

`state.yaml::eval.{crew}.agents.{agent}` carries the **pointer** plus
denormalized fields for fast read paths:

```yaml
eval:
  v2-default:
    agents:
      advocate-projects:
        # PLAN 18 F1 — required pointer
        input_hash: x1y2          # the live identity (Merkle DAG)
        # config_hash kept for backward compat (used as fallback when
        # input_hash is absent on legacy entries)
        config_hash: 44799f77
        # Cached fields for fast read paths (the source of truth is
        # the object file at the input_hash path)
        overall_score: 7.5
        scores: {technical_depth: 8.0, ownership: 7.5}
        model: claude-sonnet-4-20250514
        at: 2026-04-07T08:19:38Z
        # ...etc, mirroring object file fields...
```

For detector agents:

```yaml
        detected: true
        confidence: high
        reason: "Expected graduation May 2027"
```

## Transitive `input_hash` formula

```
input_hash = first_8_hex_chars(md5(
    "agent={agent_name}|" +
    "config={agent_config_hash}|" +
    "txt={candidate.state.txt.hash}|" +    # if present
    "md={candidate.state.md.hash}|" +      # if present
    "dep:{parent1}={parent1.input_hash}|" + # for each parent in sorted(deps)
    "dep:{parent2}={parent2.input_hash}|" +
    ...
))
```

`agent_config_hash` itself includes prompt content + model name; see
`src/agent_crews.py::config_hash`.

If any parent has no `input_hash` yet (parent not run), the function
returns `None`, signaling "blocked on parent". F4 in
`src/agents/eval_agent.py` enforces the blocking at the worker.

## History

Per-agent history is the directory listing:

```
$ ls glimpse-data/candidates/1001/evaluations/v2-default/advocate-projects/
abc12345.yaml      # latest (current input_hash)
def67890.yaml      # earlier run with different inputs
2a3b4c5d.yaml      # earlier run
```

Each file is immutable. New runs at new input_hashes append a new file.
Storage growth is bounded by the count of distinct input_hashes per
candidate (typically small — only changes when a parent re-runs or a
config changes).

## Concurrent writes

Per-file `.{input_hash}.yaml.lock` sibling file, exclusive fcntl lock.
The first writer to acquire the lock checks file existence; if absent,
writes via write-then-rename. The second writer to acquire sees the file
exists and discards (R8). LLM non-determinism for the same input is not
preserved separately — perturb the input if you want distinct outputs.

## Backward compatibility

Legacy entries have no `input_hash` field. `agents_needing_eval` falls
back to the pre-plan-18 `config_hash` check for these entries. They can
be optionally backfilled by running `tmp/ro/stamp_input_hash.py` (F1's
one-shot stamp script) which computes the transitive input_hash from
the existing parent chain and writes it back.

Existing eval YAML files at the legacy `_{config_hash}.yaml` flat layout
remain on disk forever as forensic data. The new framework does not
read or write that path.

## Reference

- Object store implementation: `src/eval_object_store.py`
- Hash computation: `src/agent_crews.py::agent_input_hash`
- Verifier: `src/agents/data_integrity_verifier.py`
