# Pipeline Execution Model

> **This is the contract.** Future code changes to `state_db.py`,
> `eval_reader.py`, `eval_agent.py`, `eval_composite.py`, `agent_crews.py`,
> `runner.py`, or `agents/{txt,md,enrich,screen}.py` MUST consult this
> document and the linked specs first.
>
> Tests that enforce this contract: `tests/test_execution_invariants.py`.

## The 10 rules

These are normative. Anything contradicting them is a defect.

### R1 — Transitive `input_hash` (Merkle DAG)

Every agent run is identified by a transitive `input_hash`:

```
input_hash = hash(
    agent_name,
    own_config_hash,           # = hash(config + prompt + model)
    candidate_state.txt.hash,  # resume content
    candidate_state.md.hash,
    [parent_input_hash for parent in sorted(deps)]  # recursive
)
```

The hash forms a Merkle DAG across the crew. Changing anything upstream
(prompt edit, model change, parent re-run, resume re-extraction) flows
through to the child's hash, triggering an automatic re-run.

Implementation: `AgentCrew.agent_input_hash(agent_name, candidate_state)`
in `src/agent_crews.py`. Returns `None` if any required parent has no
`input_hash` yet (caller treats as blocked; F4 handles the dep gating).

### R2 — `state.yaml` is a verifiable cache; daily verifier reports drift

Persisted "done" flags are OK to store **iff** they carry the evidence
(input_hashes, scores) AND there is a periodic verifier that recomputes
the evidence. A done flag without recorded evidence is a bug. A done
flag without periodic verification is also a bug because a one-time
bogus cache becomes permanent.

Implementation: `src/agents/data_integrity_verifier.py` runs as the LAST
pipeline stage on a daily interval. Walks `state.yaml::eval.{crew}.agents.{name}.input_hash`
pointers, checks each points to an existing object file at
`evaluations/{crew}/{agent}/{input_hash}.yaml`, reports drift to
`glimpse-data/logs/data_integrity/{date}.jsonl`. **Never auto-fixes.** Backfill is
operator-triggered (see [backfill.md](backfill.md)).

### R3 — Per-agent `deps` field; cycle rejection at crew load

Each agent yaml may declare:

```yaml
deps: [other_agent_name, ...]
```

The crew is a DAG built from `STAGE_DEPS` (cross-stage) plus per-agent
`deps` (within-stage). At crew load time:

- Missing deps (referencing an agent not in the same crew) → `ValueError`
- Cycles (including self-loops) → `ValueError`

Cycle detection uses 3-color DFS in
`src/agent_crews.py::_validate_dep_graph`.

Deps are sorted in place at load time so `config_hash` is order-
independent: `deps: [a, b]` and `deps: [b, a]` are semantically identical.

### R4 — Refuse to run on missing dep

An agent run **never starts** if any declared `deps` parent has no valid
`input_hash` provenance entry. The worker logs "blocked on missing
parent provenance [...]", deallocates, and moves on. The parent will be
processed by its own `eval-{parent}` stage worker first.

Implementation: `src/agents/eval_agent.py::_check_deps_or_skip` is a
pure function used by both the worker and the test suite.

### R5 — Append-only history per (agent, input_hash)

Provenance is **append-only and never wiped**. Each `(agent, input_hash)`
combination is a distinct file in the per-run object store. Multiple
input_hash values for the same agent coexist as siblings in the agent's
directory. The directory listing IS the history; no separate journal
needed.

Layout:
```
glimpse-data/candidates/{cid}/evaluations/{crew}/{agent}/{input_hash}.yaml
```

### R6 — Old eval YAML files preserved as forensic archive

The legacy `evaluations/{crew}/{agent}_{config_hash}.yaml` flat layout
remains on disk forever as forensic data. The new framework does not
read or write that path; it uses the per-run layout from R5/R7. Both
coexist; old files are never deleted.

### R7 — Object store is the source of truth

The per-run object store at the path defined in R5 is the **source of
truth** for agent run outputs. State.yaml is a derived index; if it gets
out of sync, the verifier (R2) reports drift and the operator rebuilds.

Done-ness is **"the file exists at the path corresponding to the
currently-computed input_hash"**, not a flag.

The same path scheme applies to ALL agent types — scoring, detector,
and (future) aggregator agents. There is no special-case path for
"composite".

### R8 — Atomic file-level writes via fcntl lock

Concurrent writers to the same `(agent, input_hash)` serialize via a
per-file fcntl exclusive lock. The worker checks file existence BEFORE
the LLM call (skip if exists), checks AGAIN under the lock before
writing, writes atomically (write-then-rename), releases the lock.

The second writer to land sees the file already exists and **discards
its own output**. LLM non-determinism for the same input is not
separately preserved (perturb the input if you want distinct outputs).

`profile.yaml` writes use the same atomic write-then-rename pattern,
serialized via `with_profile_lock(cid)` in `src/candidate_paths.py`.

### R9 — Parallelism preserved

- Cross-stage threads run concurrently (one thread per stage)
- Per-agent eval stages have multiple workers per stage
- Two workers writing different agents on the same candidate write to
  **disjoint files** in the object store — no shared parent dict, no
  read-modify-write
- Lease-based allocation prevents wasted duplicate work as a cost
  optimization, not a correctness requirement (the file lock handles
  correctness)

The 300s allocation TTL is documented in [parallelism.md](parallelism.md).

### R10 — Operator control files: pause vs kill

Four control files with **unambiguous semantics**:

| File | Effect |
|---|---|
| `.pause` | Freeze ALL stages temporarily (resumable, no restart) |
| `.pause.{stage}` | Freeze one stage temporarily |
| `.kill` | Permanent shutdown of ALL stages (not resumable without restart) |
| `.kill.{stage}` | Permanent shutdown of one stage |

The word "stop" is **banned in new code**. Legacy `.stop` and
`.stop.{stage}` files are treated as deprecated aliases for `.kill` /
`.kill.{stage}` with a one-shot deprecation warning in the log.

The status page surfaces a banner listing all active pause/kill files
with their age, so forgotten control files don't silently freeze the
pipeline.

Implementation: `src/shutdown.py` exposes `should_pause`, `should_kill`,
`request_pause`, `request_kill`. The pipeline loop in
`scripts/run_pipeline.py::run_stage_loop` checks both each tick.

## How to add a new agent

1. Create `glimpse-config/agents/{name}.yaml` with at minimum `name`,
   `type`, `prompt_path`, `scoring.dimensions`. Add `deps: [...]` if
   the agent consumes other agents' output (R3).
2. Add the agent name to the relevant crew config in
   `glimpse-config/agent-crews/{crew}.yaml`.
3. The pipeline auto-restarts on crew_hash change. The new agent gets
   its own `eval-{name}` stage, runs through the eval worker, lands at
   `evaluations/{crew}/{name}/{input_hash}.yaml`.
4. If the agent has `deps`, F4 will refuse to run it until the parents
   produce valid provenance. No manual ordering needed.

## How to add a new stage

See `pipeline.md` and `how-to.md`.

## How "done" is decided

Three checks in order, all must agree:

1. **`agents_needing_eval`** (`src/eval_reader.py`) — for the agent's
   transitive `input_hash`, is there a matching provenance entry in
   `state.yaml::eval.{crew}.agents.{name}.input_hash`?
2. **`is_run_done`** (`src/eval_object_store.py`) — does the object file
   exist at `evaluations/{crew}/{agent}/{input_hash}.yaml`?
3. **Daily verifier** (`src/agents/data_integrity_verifier.py`) —
   periodic out-of-band check that (1) and (2) agree.

## How "stale" is decided

`agents_needing_eval` returns the agent if any of:

- No provenance entry in state.yaml (never run)
- `input_hash` field present and differs from current expected hash (R1)
- Both `overall_score` and `detected` absent in provenance (legacy
  failed run)
- Backward compat: legacy `config_hash` differs from current

## Reference

- Test contract: `tests/test_execution_invariants.py`
