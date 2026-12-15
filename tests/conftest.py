# tests/conftest.py
# ---------------------------------------------------------------
# Shared by every test. A price load rebuilds the benchmarks that hold
# its series (benchmark.run.refresh_for_sources), and that opens the
# connection of this machine's .env: here it does nothing, so a test that
# drives a load can never write an index in the desk's database. The
# function itself is tested in tests/analytics/benchmark/test_refresh.py,
# which takes it before it is replaced.
# ---------------------------------------------------------------

import pytest

from src.pipelines.analytics.benchmark import run as benchmark_run


@pytest.fixture(autouse=True)
def refreshed(monkeypatch):
    """The sources whose benchmarks a load asked to rebuild, in order."""
    asked = []
    monkeypatch.setattr(benchmark_run, "refresh_for_sources",
                        lambda *sources: asked.append(sources) or {"rebuilt": [], "failed": []})
    return asked
