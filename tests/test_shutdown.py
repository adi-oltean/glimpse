"""Tests for shutdown/stop/pause mechanism."""

import tempfile
from pathlib import Path

import src.shutdown as shutdown


def _with_tmp_data_dir(fn):
    """Run fn with a temporary GLIMPSE_DATA_DIR."""
    old = shutdown.GLIMPSE_DATA_DIR
    old_stop = shutdown.STOP_FILE
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        shutdown.GLIMPSE_DATA_DIR = tmp_path
        shutdown.STOP_FILE = tmp_path / ".stop"
        try:
            fn(tmp_path)
        finally:
            shutdown.GLIMPSE_DATA_DIR = old
            shutdown.STOP_FILE = old_stop


def test_should_stop_default():
    def check(tmp):
        assert not shutdown.should_stop()
        assert not shutdown.should_stop("screening")
    _with_tmp_data_dir(check)


def test_global_stop():
    def check(tmp):
        shutdown.request_stop("test")
        assert shutdown.should_stop()
        assert shutdown.should_stop("screening")  # global overrides
        assert shutdown.should_stop("evaluation")
        shutdown.clear_stop()
        assert not shutdown.should_stop()
    _with_tmp_data_dir(check)


def test_per_stage_stop():
    def check(tmp):
        shutdown.request_stop("test", stage="screening")
        assert not shutdown.should_stop()  # global is clear
        assert shutdown.should_stop("screening")  # this stage stopped
        assert not shutdown.should_stop("evaluation")  # other stages fine
        shutdown.clear_stop("screening")
        assert not shutdown.should_stop("screening")
    _with_tmp_data_dir(check)


def test_clear_stop_clears_all():
    def check(tmp):
        shutdown.request_stop("a", stage="screening")
        shutdown.request_stop("b", stage="evaluation")
        shutdown.request_stop("global")
        assert shutdown.should_stop()
        assert shutdown.should_stop("screening")
        shutdown.clear_stop()  # clears global + all per-stage
        assert not shutdown.should_stop()
        assert not shutdown.should_stop("screening")
        assert not shutdown.should_stop("evaluation")
    _with_tmp_data_dir(check)


def test_is_paused_no_file():
    def check(tmp):
        assert not shutdown.is_paused("screening", 3002)
    _with_tmp_data_dir(check)


def test_is_paused_boundary():
    def check(tmp):
        (tmp / ".pause.screening.after_3002").write_text("test\n")
        # At or below boundary: not paused
        assert not shutdown.is_paused("screening", 3001)
        assert not shutdown.is_paused("screening", 3002)
        # Above boundary: paused
        assert shutdown.is_paused("screening", 3003)
        assert shutdown.is_paused("screening", 9999)
        # Other stages: not affected
        assert not shutdown.is_paused("evaluation", 9999)
    _with_tmp_data_dir(check)


def test_get_pause_boundary():
    def check(tmp):
        assert shutdown.get_pause_boundary("screening") is None
        (tmp / ".pause.screening.after_3002").write_text("")
        assert shutdown.get_pause_boundary("screening") == 3002
        assert shutdown.get_pause_boundary("evaluation") is None
    _with_tmp_data_dir(check)


def test_clear_pause():
    def check(tmp):
        (tmp / ".pause.screening.after_100").write_text("")
        (tmp / ".pause.evaluation.after_200").write_text("")
        shutdown.clear_pause("screening")
        assert shutdown.get_pause_boundary("screening") is None
        assert shutdown.get_pause_boundary("evaluation") == 200
        shutdown.clear_pause()
        assert shutdown.get_pause_boundary("evaluation") is None
    _with_tmp_data_dir(check)
