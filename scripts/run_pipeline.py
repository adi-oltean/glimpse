"""Pipeline runner: each stage loops until done, runs all stages concurrently.

Each stage:
1. Checks for work (candidates needing this stage with upstream complete)
2. Processes available candidates
3. If nothing to do, sleeps 30s and retries
4. Exits only when: all candidates processed OR .stop file exists

All stages run concurrently as threads. No sequential dependencies.
Each stage independently checks its own prerequisites via pipeline-state.
"""

import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.config import DEMO_MODE, GLIMPSE_DATA_DIR
from src.shutdown import should_stop, clear_stop

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("pipeline")

PYTHON = str(Path(sys.executable))

def _build_stages(crew_name: str = "v2-default", since: str = ""):
    """Build stage list. Eval is split into per-agent stages + composite."""
    stages = [
        {"name": "gh_sync", "cmd": [PYTHON, "-m", "src.greenhouse.sync"], "interval": 900},
        {"name": "jd_sync", "cmd": [PYTHON, "scripts/sync_job_descriptions.py"], "interval": 3600},
        {"name": "text_extraction", "cmd": [PYTHON, "-m", "src.agents.text_extract"]},
        {"name": "md_conversion", "cmd": [PYTHON, "-m", "src.agents.batch_md"]},
        {"name": "enrichment", "cmd": [PYTHON, "-m", "src.agents.enrich"]},
        {"name": "pre-screening", "cmd": [PYTHON, "-m", "src.agents.screen", "--set", crew_name,
                                          "--phase", "pre-screen", "--model", "claude-sonnet-4-20250514"]},
        {"name": "screening", "cmd": [PYTHON, "-m", "src.agents.screen", "--set", crew_name,
                                       "--phase", "screen", "--model", "claude-opus-4-20250514"]},
    ]

    # Per-agent evaluation stages (eval agents only, not screening agents)
    try:
        from src.agent_crews import load_agent_crew
        crew = load_agent_crew(crew_name)
        for agent_name in crew.eval_agent_names():
            cmd = [PYTHON, "-m", "src.agents.eval_agent", "--agent", agent_name, "--set", crew_name]
            if since:
                cmd.extend(["--since", since])
            stages.append({
                "name": f"eval-{agent_name}",
                "cmd": cmd,
                "workers": 2,
            })
    except Exception as e:
        logger.warning("Could not load agent crew for eval stages: %s", e)
        stages.append({"name": "evaluation", "cmd": [PYTHON, "-m", "src.agents.evaluate"]})

    # Plan 18 P9 (Q19/R7): the singleton `eval-composite` stage is gone.
    # Composites are now `agent_type: aggregator` agents (e.g.
    # `composite-weighted-mean`) that run via the same `eval-{agent}`
    # stage as scoring/detector agents. Their `deps` field ensures they
    # only run after the agents they consume are valid (F4).

    stages.extend([
        {"name": "ranking", "cmd": [PYTHON, "-m", "src.ranking_stage", "--crew", crew_name], "interval": 300},
        {"name": "indexing", "cmd": [PYTHON, "-m", "src.search.incremental_index", "--crew", crew_name], "interval": 60},
        {"name": "consistency", "cmd": [PYTHON, "scripts/check_consistency.py"], "interval": 300},
        # Plan 18 P7 / F8: daily integrity verifier. The LAST stage in
        # the DAG. Walks state.yaml input_hash pointers vs the per-run
        # object store; reports drift to logs/data_integrity/{date}.jsonl.
        # Never auto-fixes — backfill is operator-triggered.
        {"name": "data_integrity_verifier",
         "cmd": [PYTHON, "-m", "src.agents.data_integrity_verifier", "--crew", crew_name],
         "interval": 86400},  # daily
    ])
    return stages

STAGES = _build_stages()

DEFAULT_RETRY_INTERVAL = 30  # seconds between retries when no work found


def run_stage_loop(stage: dict):
    """Run a stage in a loop until killed.

    Plan 18 R10 / F7: distinguishes pause (sleep, resumable) from kill
    (exit, not resumable). Three states each tick:

    - .kill or .kill.{stage} → exit cleanly. Thread is gone; restoring
      requires a pipeline restart.
    - .pause or .pause.{stage} → sleep for one interval, then re-check.
      No work is processed while paused. Removing the file resumes work.
    - otherwise → process one batch of work, then sleep until next tick.
    """
    from src.shutdown import should_kill, should_pause

    name = stage["name"]
    cmd = stage["cmd"]
    consecutive_noop = 0
    interval = stage.get("interval", DEFAULT_RETRY_INTERVAL)
    _was_paused = False  # so we log resumption only on transition

    while True:
        if should_kill(name):
            break

        if should_pause(name):
            if not _was_paused:
                logger.info("[%s] Paused (control file detected)", name)
                _was_paused = True
            # Sleep one tick and re-check; never process work while paused.
            for _ in range(interval):
                if should_kill(name):
                    break
                time.sleep(1)
            continue

        if _was_paused:
            logger.info("[%s] Resumed (pause file removed)", name)
            _was_paused = False

        logger.info("[%s] Starting run...", name)
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
            output = result.stdout + result.stderr

            # Check if the stage actually did work
            if "nothing to do" in output.lower() or "0 new" in output:
                consecutive_noop += 1
                logger.info("[%s] No work found (attempt %d)", name, consecutive_noop)
            else:
                consecutive_noop = 0
                logger.info("[%s] Completed a run", name)

        except subprocess.TimeoutExpired:
            logger.error("[%s] Timed out after 1 hour, restarting", name)
            consecutive_noop = 0
        except Exception as e:
            logger.error("[%s] Failed: %s", name, e)
            consecutive_noop += 1

        if should_kill(name):
            break

        # Never exit — new candidates arrive continuously via GH sync.
        # Just keep looping and checking for work.

        # Sleep before retry; check for kill/pause every second
        logger.info("[%s] Sleeping %ds before retry...", name, interval)
        for _ in range(interval):
            if should_kill(name):
                break
            time.sleep(1)

    logger.info("[%s] Exiting", name)


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Pipeline runner")
    parser.add_argument("--crew", default="v2-default", help="Agent crew name")
    parser.add_argument("--since", default="", help="Only eval candidates applied since YYYY-MM-DD")
    args = parser.parse_args()

    global STAGES
    STAGES = _build_stages(crew_name=args.crew, since=args.since)

    # Track crew hash to detect config changes
    from src.agent_crews import load_agent_crew
    _crew = load_agent_crew(args.crew)
    _crew_hash = _crew.crew_hash()

    logger.info("Pipeline starting with %d stages (crew=%s, hash=%s)", len(STAGES), args.crew, _crew_hash)

    # Run consistency check
    subprocess.run([PYTHON, "scripts/check_consistency.py"])

    # Start StateDB process (backs off if already running)
    statedb_proc = subprocess.Popen(
        [PYTHON, "scripts/run_statedb.py"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    time.sleep(2)  # let it bind or back off
    if statedb_proc.poll() is not None:
        logger.info("StateDB already running (backed off)")
        statedb_proc = None
    else:
        logger.info("Started StateDB (pid=%d)", statedb_proc.pid)

    # Clear any stale stop
    clear_stop()

    # Start Slack command poller
    try:
        from src.slack_commands import start_poller_thread
        start_poller_thread()
        logger.info("Slack command poller started")
    except Exception as e:
        logger.warning("Slack poller not started: %s", e)

    # SIGTERM handler: graceful shutdown
    def _sigterm_handler(signum, frame):
        logger.info("SIGTERM received, requesting stop...")
        from src.shutdown import request_stop
        request_stop("SIGTERM received")

    signal.signal(signal.SIGTERM, _sigterm_handler)

    # Start all stages as threads (multi-worker stages get N threads)
    threads = []
    for stage in STAGES:
        num_workers = stage.get("workers", 1)
        for w in range(num_workers):
            worker_stage = dict(stage)
            if num_workers > 1:
                worker_stage["name"] = f"{stage['name']}-w{w}"
                worker_stage["cmd"] = stage["cmd"] + ["--worker-id", f"w{w}"]
            t = threading.Thread(target=run_stage_loop, args=(worker_stage,), name=worker_stage["name"])
            t.daemon = True
            t.start()
            threads.append(t)
            logger.info("Started %s", worker_stage["name"])

    # Wait for all to finish or stop signal. Check crew hash for config changes.
    _hash_check_interval = 60  # seconds
    _last_hash_check = time.time()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(5)
            if should_stop():
                logger.info("Stop requested, waiting for stages to finish...")
                for t in threads:
                    t.join(timeout=60)
                break

            # Periodically check if crew config changed → auto-restart
            if time.time() - _last_hash_check > _hash_check_interval:
                _last_hash_check = time.time()
                try:
                    _new_crew = load_agent_crew(args.crew)
                    _new_hash = _new_crew.crew_hash()
                    if _new_hash != _crew_hash:
                        logger.warning("Crew config changed (%s → %s), auto-restarting...",
                                       _crew_hash, _new_hash)
                        from src.shutdown import request_stop
                        request_stop("crew config changed")
                        # Wait for threads to finish
                        for t in threads:
                            t.join(timeout=60)
                        # Clear stop and re-exec
                        clear_stop()
                        logger.info("Re-executing pipeline with new crew config...")
                        os.execv(sys.executable, [sys.executable] + sys.argv)
                except Exception:
                    pass
    except KeyboardInterrupt:
        logger.info("Ctrl+C, requesting stop...")
        from src.shutdown import request_stop
        request_stop("keyboard interrupt")
        for t in threads:
            t.join(timeout=30)

    # Stop StateDB (if we started it)
    if statedb_proc:
        statedb_proc.terminate()
        statedb_proc.wait(timeout=5)
        logger.info("StateDB stopped")

    logger.info("Pipeline finished")


if __name__ == "__main__":
    if DEMO_MODE:
        sys.exit("Live pipeline disabled for synthetic profiles. Use scripts/run-demo.sh.")
    main()
