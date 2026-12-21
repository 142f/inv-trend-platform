"""Deterministic regressions distilled from the real-data bug-fix iteration."""

from __future__ import annotations

import importlib.machinery
from datetime import datetime, timezone
from pathlib import Path

import pytest

from inv_trend.application.market_panels import classify_row_status
from inv_trend.data.freshness import bar_freshness, market_freshness


ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


def test_bar_freshness_rejects_future_clock_and_nonfinite_epoch() -> None:
    future = bar_freshness([{"date": "2026-12-25"}], now=NOW, max_age_days=4)
    assert future["fresh"] is False
    assert future["status"] == "clock_skew"
    for value in (float("nan"), float("inf"), float("-inf")):
        report = bar_freshness([{"date": value}], now=NOW, max_age_days=4)
        assert report["fresh"] is False
        assert report["latest_bar"] is None


def test_market_freshness_rejects_future_row() -> None:
    report = market_freshness(
        [{"symbol": "A", "as_of": "2026-12-25"}], now=NOW, max_age_days=4,
    )
    assert report["fresh"] is False
    assert report["status"] == "clock_skew"
    assert report["future_symbols"] == ["A"]


def test_no_direction_row_cannot_be_executable_without_allocation_audit() -> None:
    row = {
        "symbol": "BAD",
        "warmup_ok": True,
        "decision": {
            "rating": {"grade": "A", "direction": None},
            "regime": {"regime": "NEUTRAL", "applicable": True},
            "sizing": {"state_scale": 1.0},
            "breakouts": [
                {"period": 20, "direction": "long", "triggered": True,
                 "distance_pct": -1.0},
            ],
        },
    }
    assert classify_row_status([row], {})["BAD"] == "not_applicable"


@pytest.fixture(scope="module")
def script_under_test():
    name = "us_top100_bugfix_regression"
    return importlib.machinery.SourceFileLoader(
        name, str(ROOT / "scripts" / "美股前100指标.py")
    ).load_module()


@pytest.mark.parametrize(
    "argv",
    (
        ["--equity", "-1"],
        ["--equity", "0"],
        ["--risk-pct", "-0.1"],
        ["--risk-pct", "0"],
        ["--max-age-days", "-1"],
        ["--max-age-days", "0"],
    ),
)
def test_cli_rejects_nonpositive_parameters(script_under_test, argv) -> None:
    with pytest.raises(SystemExit) as exc:
        script_under_test._parse_args(argv)
    assert exc.value.code == 2


def test_gate_helpers_read_index_states_and_directions(script_under_test) -> None:
    rows = [
        {"symbol": "QQQ", "decision": {"regime": {"regime": "TREND_FRIENDLY",
                                                  "direction": "long"}}},
        {"symbol": "SPY", "decision": {"regime": {"regime": "EXTREME_RISK",
                                                  "direction": "short"}}},
    ]
    assert script_under_test._index_states(rows) == {
        "QQQ": "TREND_FRIENDLY",
        "SPY": "EXTREME_RISK",
    }
    assert script_under_test._index_directions(rows) == {"QQQ": "long", "SPY": "short"}
