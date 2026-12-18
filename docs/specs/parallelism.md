# Pipeline Parallelism

> Plan 18 deliverable 5/6. Authoritative reference for what runs in
> parallel, what doesn't, and the lease-based allocation that prevents
> wasted duplicate work.

## Cross-stage parallelism

Each pipeline stage runs as a thread in `scripts/run_pipeline.py`. All
stages start together and run concurrently — no sequential ordering.
Each stage thread independently checks its own readiness via
`get_work(stage, crew=crew_name)` and processes whatever is ready.

```
gh_sync ─┐
jd_sync ─┤
text_extraction ─┐                                     │
md_conversion   ─┤                                     │
enrichment      ─┤  (concurrent threads)               │
pre-screening   ─┤                                     │
screening       ─┤                                     │
eval-{agent} × N ─┤                                     │
eval-composite  ─┤                                     │
ranking         ─┤                                     │
indexing        ─┤                                     │
consistency     ─┤                                     │
data_integrity_verifier ─┘                             │
                                                       │
                                                       └── all run in parallel
                                                            (threads in run_pipeline.py)
```

## Within-stage parallelism (per-agent eval workers)

Per-agent eval stages have multiple workers per stage. Each worker is
its own thread. The default is `workers: 2` per agent (defined in
`scripts/run_pipeline.py::_build_stages`).

Two workers within the same `eval-{agent}` stage are coordinated by the
StateDB lease-based allocator: each worker calls `allocate_work` and
gets a non-overlapping batch of candidates. They run concurrently
without touching each other's batches.

## Disjoint writes (R9)

Two workers writing **different agents** on the same candidate write to
**disjoint files** in the per-run object store:

```
runs by worker A: evaluations/{crew}/advocate-projects/{input_hash}.yaml
runs by worker B: evaluations/{crew}/screener-quality/{input_hash}.yaml
```

There is **no shared parent dict** in the file layout for different
agents. The state.yaml index is updated separately by each worker; if
the index update races, only the index is affected (the object files
are intact). The daily verifier (R2) reports any drift; the operator
rebuilds the index manually.

This is the structural fix for the "lost provenance writes" bug class
(plan 18 C2). The previous design had all agents under a single
`state.yaml::eval.{crew}.agents` dict that all workers had to
read-modify-write, causing concurrent writers to clobber each other's
modifications. After plan 18, that path is dead.

## Lease-based allocation

The StateDB allocator (`src/state_db.py::allocate_work`) prevents two
workers from running the same agent on the same candidate at the same
time. This is a **cost optimization**, not a correctness requirement
(R9): with content-addressed file writes (plan 18 R7), two workers
writing the same `(agent, input_hash)` would produce identical content
at the same path; the second writer's content is discarded by the file
lock (R8). So the worst case is wasted LLM cost, not data corruption.

The allocator coordinates workers by:

1. Worker A calls `allocate_work("eval-detector-intern", limit=5)`.
2. StateDB returns a batch of 5 candidate IDs and records each as
   "claimed by stage `eval-detector-intern`" with a timestamp.
3. Worker A processes the batch, calls `update(cid, "eval", ...)` per
   candidate.
4. On normal completion, the candidate drops out of the work queue
   naturally (its provenance is now valid).
5. On crash, the claim auto-expires after **300 seconds** (the
   `ALLOCATION_TTL`). Another worker can pick up the candidate after
   the TTL elapses.

The 300s TTL is documented in `src/state_db.py:84` and tested by
`tests/test_work_allocation.py::test_stale_allocations_expire`.

### Trade-offs of the 300s TTL

- **Pro**: Simple. Crashed workers don't lock candidates forever.
- **Con**: A slow LLM call (Opus chains can exceed 5 minutes) could
  lose its claim mid-flight and a duplicate worker grabs the same
  candidate. The duplicate work is wasted but harmless (file lock
  ensures only one output is written).
- **Future**: Replace TTL with heartbeat lease renewal. Worker
  periodically refreshes its claim every 60s; the lease only expires
  if the worker stops heartbeating. This eliminates the arbitrary 300s
  number. Documented as plan 18 deferred work.

## Pause and kill semantics (plan 18 R10 / F7)

Each stage thread checks two control flags every tick:

| Check | Effect |
|---|---|
| `should_kill(stage)` returns True (`.kill` or `.kill.{stage}` exists) | Thread exits cleanly. Restoring requires pipeline restart. |
| `should_pause(stage)` returns True (`.pause` or `.pause.{stage}` exists) | Thread sleeps one tick interval and re-checks. Resumable by removing the file. |
| Neither | Thread runs one batch of work, sleeps until next tick. |

Per-candidate pause boundaries (`.pause.{stage}.after_{cid}`) are a
separate concept handled by `is_paused` in `src/shutdown.py`; not
related to the four control files above.

The status page surfaces a banner listing all active pause/kill files
with their age, so forgotten control files don't silently freeze the
pipeline (R10).

## What's NOT parallel (today)

- **Composite finalization**: `eval-composite` runs as a single thread.
  Future: aggregator-as-agent (plan 18 R7, P9 cleanup) makes composite
  just another `eval-{agent}` stage with its own worker pool.
- **Indexing**: single thread. Could be sharded by candidate_id range
  but current scale doesn't need it.
- **Ranking**: single thread. Same.
- **Greenhouse sync**: single thread by design (rate-limited by GH).
- **Daily verifier**: single thread, runs once per day.

## Sharding / horizontal scaling

The pipeline runs on one host, single process. There's no sharding by
candidate_id, no horizontal scaling. The natural shard key would be
`candidate_id mod N`, but:

- The bottleneck is LLM latency, not CPU/IO
- Adding sharding would require coordinating allocation across
  processes (currently allocation is in-process via the StateDB
  in-memory `_allocated` dict)

Sharding is documented as a **future scaling option** in this spec
file. Not in plan 18; revisit if scale grows.

## Reference

- Allocation code: `src/state_db.py::allocate_work`,
  `src/state_db.py::expire_stale_allocations`
- Stage threading: `scripts/run_pipeline.py::run_stage_loop`
- Pause/kill: [execution-model.md](execution-model.md) R10
- Object store + lock: `src/eval_object_store.py`
