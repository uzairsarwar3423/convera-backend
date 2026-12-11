"""Smoke tests for the Convera Python Engine Phase 1 skeleton."""

from pathlib import Path

from convera_engine import __version__
from convera_engine.config import EngineConfig


def test_package_version() -> None:
    assert __version__ == "0.4.0"


def test_config_from_env_defaults(monkeypatch) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("WORKER_CONCURRENCY", raising=False)
    config = EngineConfig.from_env()
    assert config.env == "development"
    assert config.worker_queue_name == "convert-fast"
    assert config.worker_concurrency == 4
    assert config.temp_work_dir == Path("/tmp/convera-jobs")
    assert config.max_job_timeout_seconds == 180
