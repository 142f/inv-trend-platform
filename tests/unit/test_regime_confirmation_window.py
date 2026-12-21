"""The desk must confirm a regime on the whole tape, not the last N bars."""

from types import SimpleNamespace

import pandas as pd

from inv_trend.application.market_panels.决策推导 import _regime
from inv_trend.application.strategy_config import DailyChecksConfig
from inv_trend.core.regime import TREND_FRIENDLY


def test_one_bar_blip_does_not_become_the_confirmed_regime() -> None:
    count = 40
    base = pd.DataFrame(
        {
            "close": [100.0 + i for i in range(count)],
            "sma_55": [90.0] * count,
            "sma_120": [80.0] * count,
            "adx": [40.0] * count,
            "plus_di": [30.0] * count,
            "minus_di": [10.0] * count,
            "atr_percentile": [0.5] * count,
            "relative_volume": [1.2] * count,
        }
    )
    # Left edge of a 3-bar lookback. Classifying only those three bars
    # adopts this blip as the incumbent and keeps it after the tape recovers.
    base.loc[count - 3, "close"] = 85.0
    base.loc[count - 3, "adx"] = 10.0

    verdict = _regime(SimpleNamespace(base=base), DailyChecksConfig())

    assert verdict.regime == TREND_FRIENDLY
    evidence = " ".join(verdict.evidence)
    assert "raw_state=TREND_FRIENDLY" in evidence
    assert "confirmed_state=TREND_FRIENDLY" in evidence
