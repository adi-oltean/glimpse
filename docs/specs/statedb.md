# StateDB Specification

## Architecture

Single-process FastAPI server on Unix socket `glimpse-data/.statedb.sock`.
Holds all candidate state in memory. Sole writer to `state.yaml` files.

**Memory model**: in-memory dict is truth → persisted to disk on update → cached to msgpack for fast restart.

## Endpoints

### State Updates
| Method | Path | Body | Purpose |
|--------|------|------|---------|
| POST | `/update` | `{candidate_id, stage, ...fields}` | Update candidate stage state |
| POST | `/log-checkpoint` | `{stage, ts, log_path, cost}` | Activity event for sparklines |

### Work Allocation
| Method | Path | Params/Body | Purpose |
|--------|------|-------------|---------|
| GET | `/work/{stage}` | `?limit=0&crew=v2-default` | List ready candidates |
| POST | `/allocate-work/{stage}` | `{limit, work_stage, crew}` | Reserve non-overlapping batch |
| POST | `/deallocate-work/{stage}` | `{ids}` | Free batch |
| POST | `/backoff` | `{candidate_ids, duration_seconds}` | Exclude IDs from work/disk writes |
| POST | `/backoff/release` | `{candidate_ids}` or `{}` | Release backoff, reload from disk |

### Queries
| Method | Path | Purpose |
|--------|------|---------|
| GET | `/state/{cid}` | Single candidate state |
| GET | `/stats` | Global counts |
| GET | `/status` | Per-stage summary for status page |
| GET | `/errors` | Error list |
| GET | `/health` | Memory, uptime, perf percentiles, warmup |
| GET | `/diagnostics` | Allocation health |

### Cached Aggregations (refreshed every 60s)
| Method | Path | Purpose |
|--------|------|---------|
| GET | `/sparklines` | 48-bucket activity histograms from live counters when the cache is empty |
| GET | `/stage-detail/{stage}` | Recent activity + cost |
| GET | `/scatter` | Full scatter plot data |
| GET | `/perf` | Slow request log |
| GET | `/costs` | Cost tracking |

## Caching

## Epoch

Random 8-char hex generated on every startup. Returned in `X-StateDB-Epoch`
header on every response. Workers track the epoch — if it changes,
`StateDBEpochChanged` is raised and the worker exits cleanly (old allocations
are gone from the new StateDB instance).

## Backoff API

`POST /backoff {candidate_ids, duration_seconds, persistent}` — excludes
candidates from work queues and disk writes. `POST /backoff/release` to
release. If `persistent=true`, IDs written to `glimpse-data/.backoff` file
and survive StateDB restarts. Migration scripts create this file first.

## Caching

| Cache | File | Purpose | Rebuild |
|-------|------|---------|---------|
| State cache | `.state_cache.msgpack` | Fast startup (~100ms vs ~25s YAML scan) | Auto-rebuilt on startup if missing/corrupt |
| Scores cache | `.scores_cache.msgpack` | Scatter plot scores | Rebuilt from eval provenance |
| Rankings cache | `.rankings_cache.msgpack` | WA/lexicase/pareto rankings | Rebuilt by ranking stage |

## Log Checkpoint Protocol

Sparklines track per-stage activity. Stages write to active log files;
StateDB must not read files another process is writing to.

**Warm (normal)**: Stage writes log entry → calls `/log-checkpoint {stage, ts, cost}` →
StateDB increments ring buffer from timestamp. Zero file reads.

**Cold (first call after restart)**: Stage calls `/log-checkpoint` with log_path + log_bytes →
StateDB reads file from byte 0 to log_bytes to populate ring buffer. Sets position.

**Startup**: `spark_backfill()` reads `*_sealed.jsonl` files only. Active files
filled lazily by first checkpoint from each stage.

**Sealed log protocol**: Active log → renamed to `_sealed.jsonl` on process exit.
Orphaned active logs (from crashes) sealed by StateDB on startup.

## Operations

### Critical Rules

- **NEVER edit state.yaml while StateDB is running** — it will overwrite your changes
- **ALWAYS delete `.state_cache.msgpack` after disk edits** — cache is stale
- **Stop order**: pipeline → web → StateDB
- **Start order**: StateDB (wait for ready) → web → pipeline
- **To delete a key from state**: must stop StateDB, edit YAML, delete cache, restart

### Safe Migration Procedure

1. Stop ALL services (pipeline first, then web, then StateDB)
2. Write migration script in `tmp/rw/`
3. Run migration on disk — StateDB is stopped so no overwrites
4. Delete `.state_cache.msgpack`
5. Verify with check script
6. Start services (StateDB → web → pipeline)

### Schema Changes Without Restart

| Change | Safe? |
|--------|-------|
| New prompt (.prompt.md) | Yes — loaded from disk on each run, hash change triggers re-eval |
| New crew config YAML | Yes — start second pipeline with `--crew new-crew` |
| New agent in crew | Yes — pipeline spawns new stage on next cycle |
| New pipeline stage | No — requires restart (STAGES, STAGE_DEPS are module constants) |
| StateDB code change | No — requires StateDB restart |

### Backfill Strategy

For agents whose config didn't change (only hash computation changed):
copy old eval file to new hash filename + update provenance hash in state.yaml.
See `tmp/rw/backfill_unchanged_agents.py` for the pattern.

### Timing

| Phase | Cold start | Warm start |
|-------|-----------|------------|
| load_state | 20-25s (YAML scan) | 0.2-0.4s (msgpack) |
| init_cache | 8-15s (sparklines + scatter) | 8-15s |
| Total warmup | 30-50s | 10-15s |

## Key Files

- `scripts/run_statedb.py` — HTTP server, endpoints
- `src/state_db.py` — StateDB class, in-memory state, caching
- `src/statedb_client.py` — HTTP client used by pipeline stages
