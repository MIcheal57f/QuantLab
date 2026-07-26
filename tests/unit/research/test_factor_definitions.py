from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from ashare_quant.research.factor_definitions import (
    FactorDefinitionError,
    FactorKind,
    FactorSpec,
    create_factor,
    registered_factor_kinds,
)


def test_registry_exposes_registered_price_factors() -> None:
    assert registered_factor_kinds() == (
        FactorKind.MOMENTUM,
        FactorKind.REVERSAL,
        FactorKind.VOLATILITY,
    )


def test_reversal_is_negative_lagged_return_with_explicit_metadata() -> None:
    panel = pd.DataFrame(
        {
            "listing_id": ["A", "A", "A", "B", "B", "B"],
            "trading_date": [
                date(2024, 1, 2),
                date(2024, 1, 3),
                date(2024, 1, 4),
                date(2024, 1, 2),
                date(2024, 1, 3),
                date(2024, 1, 4),
            ],
            "adjusted_close": [10.0, 11.0, 12.0, 20.0, 18.0, 16.0],
        }
    )

    factor = create_factor(
        FactorSpec(
            kind=FactorKind.REVERSAL,
            lookback_sessions=2,
        )
    )
    computed = factor.compute(panel)

    assert factor.metadata.name == "reversal_2"
    assert factor.metadata.higher_is_better
    assert computed.reference_dates.iloc[2] == date(2024, 1, 2)
    assert computed.values.iloc[2] == pytest.approx(-(12.0 / 10.0 - 1.0))
    assert computed.values.iloc[5] == pytest.approx(-(16.0 / 20.0 - 1.0))


def test_factor_rejects_unsorted_input() -> None:
    panel = pd.DataFrame(
        {
            "listing_id": ["A", "A"],
            "trading_date": [date(2024, 1, 3), date(2024, 1, 2)],
            "adjusted_close": [11.0, 10.0],
        }
    )
    factor = create_factor(
        FactorSpec(
            kind=FactorKind.MOMENTUM,
            lookback_sessions=1,
        )
    )

    with pytest.raises(FactorDefinitionError) as captured:
        factor.compute(panel)

    assert captured.value.code == "UNSORTED_FACTOR_INPUT"


def test_volatility_uses_exactly_lookback_daily_returns_and_sample_stddev() -> None:
    panel = pd.DataFrame(
        {
            "listing_id": ["A"] * 5,
            "trading_date": [date(2024, 1, day) for day in range(2, 7)],
            "adjusted_close": [100.0, 110.0, 99.0, 108.9, 119.79],
        }
    )
    factor = create_factor(
        FactorSpec(
            kind=FactorKind.VOLATILITY,
            lookback_sessions=3,
        )
    )

    computed = factor.compute(panel)
    expected_returns = np.array([0.10, -0.10, 0.10])

    assert factor.metadata.name == "volatility_3"
    assert not factor.metadata.higher_is_better
    assert factor.metadata.return_observation_count == 3
    assert factor.metadata.standard_deviation_ddof == 1
    assert computed.reference_dates.iloc[3] == date(2024, 1, 2)
    assert computed.window_start_dates.iloc[3] == date(2024, 1, 2)
    assert computed.window_end_dates.iloc[3] == date(2024, 1, 5)
    assert computed.window_observation_counts.iloc[3] == 3
    assert computed.values.iloc[3] == pytest.approx(expected_returns.std(ddof=1))


def test_volatility_does_not_fill_or_skip_missing_price_returns() -> None:
    panel = pd.DataFrame(
        {
            "listing_id": ["A"] * 5,
            "trading_date": [date(2024, 1, day) for day in range(2, 7)],
            "adjusted_close": [100.0, 110.0, np.nan, 108.9, 119.79],
        }
    )
    factor = create_factor(FactorSpec(kind=FactorKind.VOLATILITY, lookback_sessions=3))

    computed = factor.compute(panel)

    assert computed.window_observation_counts.iloc[4] == 1
    assert pd.isna(computed.values.iloc[4])


def test_volatility_rejects_window_too_short_for_sample_stddev() -> None:
    with pytest.raises(FactorDefinitionError) as captured:
        create_factor(FactorSpec(kind=FactorKind.VOLATILITY, lookback_sessions=1))

    assert captured.value.code == "INVALID_FACTOR_LOOKBACK"
