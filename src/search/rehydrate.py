"""Run one pass against the same per-crew search collection as the UI."""

import logging

from src.search.incremental_index import run_incremental_index


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    run_incremental_index(once=True)


if __name__ == "__main__":
    main()
