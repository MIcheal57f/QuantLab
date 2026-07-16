from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from ashare_quant.research.factor_definitions import (
    FactorDefinitionError,
    FactorKind,
    FactorSpec,
    create_factor,
    registered_factor_kinds,
)


def test_registry_exposes_momentum_and_reversal() -> None:
    assert registered_factor_kinds() == (
        FactorKind.MOMENTUM,
        FactorKind.REVERSAL,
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
