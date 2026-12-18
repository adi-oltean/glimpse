#!/usr/bin/env python3
"""Watchdog: monitors pipeline workers and restarts them if stuck.

Runs as a long-lived process. Checks pipeline status every 60s.
If a worker hasn't made progress in 5 minutes, kills and restarts it.

Usage: .venv/bin/python scripts/watchdog.py
"""

import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.pipeline_status import load_status, update_stage

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s watchdog: %(message)s",
)
logger = logging.getLogger(__name__)

STALE_THRESHOLD = 300  # 5 minutes without progress = stuck
CHECK_INTERVAL = 60  # check every 60 seconds

# Worker definitions: name -> command
WORKERS = {
    "enrichment": [sys.executable, "-m", "src.agents.enrich"],
    "md_conversion": [sys.executable, "-m", "src.agents.batch_md"],
    "evaluation": [sys.executable, "-m", "src.agents.evaluate"],
}

# Track worker processes and their last known progress
worker_procs: dict[str, subprocess.Popen] = {}
last_progress: dict[str, tuple[int, float]] = {}  # name -> (processed_items, timestamp)


def start_worker(name: str) -> None:
    """Start or restart a worker process."""
    # Kill existing if any
    if name in worker_procs:
        proc = worker_procs[name]
        if proc.poll() is None:
            logger.info("Killing stuck %s (pid %d)", name, proc.pid)
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)

    logger.info("Starting %s worker", name)
    update_stage(name, state="running", message="Started by watchdog")

    proc = subprocess.Popen(
        WORKERS[name],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        preexec_fn=os.setsid,  # new process group so we can kill it
    )
    worker_procs[name] = proc
    last_progress[name] = (0, time.time())


def check_workers() -> None:
    """Check all workers for progress and restart if stuck."""
    status = load_status()

    for name in WORKERS:
        # Check if process is still alive
        proc = worker_procs.get(name)
        if proc is None or proc.poll() is not None:
            # Process died or never started
            exit_code = proc.returncode if proc else None
            logger.info("%s worker exited (code=%s), restarting", name, exit_code)
            start_worker(name)
            continue

        # Check for progress
        stage = status.stages.get(name)
        if not stage:
            continue

        current = stage.processed_items
        last_items, last_time = last_progress.get(name, (0, time.time()))

        if current > last_items:
            # Made progress
            last_progress[name] = (current, time.time())
        else:
            # No progress — check how long
            stale_seconds = time.time() - last_time
            if stale_seconds > STALE_THRESHOLD:
                logger.warning(
                    "%s stuck for %.0fs at %d/%d — restarting",
                    name, stale_seconds, current, stage.total_items,
                )
                update_stage(name, state="failed",
                            error=f"Stuck for {int(stale_seconds)}s, restarted by watchdog")
                start_worker(name)

        # Check if completed
        if stage.state == "completed" or (stage.total_items > 0 and current >= stage.total_items):
            logger.info("%s completed (%d/%d)", name, current, stage.total_items)
            # Don't restart — let it sleep and recheck for new candidates later
            # Kill the process if it's done
            if proc.poll() is None:
                proc.terminate()
            # Restart after a longer delay
            last_progress[name] = (current, time.time() + 600)  # wait 10min before restart


def run():
    logger.info("Watchdog starting — monitoring %d workers", len(WORKERS))
    logger.info("Stale threshold: %ds, check interval: %ds", STALE_THRESHOLD, CHECK_INTERVAL)

    # Start all workers
    for name in WORKERS:
        start_worker(name)

    try:
        while True:
            time.sleep(CHECK_INTERVAL)
            check_workers()
    except KeyboardInterrupt:
        logger.info("Shutting down workers...")
        for name, proc in worker_procs.items():
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except ProcessLookupError:
                    pass
        logger.info("Watchdog stopped")


if __name__ == "__main__":
    run()
