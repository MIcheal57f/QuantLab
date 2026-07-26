from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest
from pydantic import ValidationError

from ashare_quant.portfolio.target_portfolio import (
    TargetPortfolioRequest,
    _compute_target_portfolio,
    _normalized_weights,
)
from tests.integration.data.test_research_sample import COMMIT


def request(**overrides: object) -> TargetPortfolioRequest:
    values: dict[str, object] = {
        "target_portfolio_id": "three-factor-top2-m3a",
        "factor_inputs": (
            {"dataset_id": "momentum-dataset", "weight": 1.0, "higher_is_better": True},
            {"dataset_id": "reversal-dataset", "weight": 1.0, "higher_is_better": True},
            {
                "dataset_id": "volatility-dataset",
                "weight": 1.0,
                "higher_is_better": False,
            },
        ),
        "analysis_start": date(2024, 1, 8),
        "analysis_end": date(2024, 1, 9),
        "top_n": 2,
        "minimum_aligned_instruments": 4,
        "rebalance_interval_sessions": 1,
        "cash_reserve_weight": 0.1,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return TargetPortfolioRequest.model_validate(values)


def test_request_rejects_duplicate_factor_inputs() -> None:
    with pytest.raises(ValidationError, match="unique dataset_id"):
        request(
            factor_inputs=(
                {"dataset_id": "momentum-dataset", "weight": 1.0, "higher_is_better": True},
                {"dataset_id": "momentum-dataset", "weight": 1.0, "higher_is_better": True},
            )
        )


def test_direction_adjusted_weighted_score_top_n_and_cash_are_deterministic() -> None:
    portfolio_request = request()
    sources = _sources()

    computed = _compute_target_portfolio(
        request=portfolio_request,
        sources=sources,
        normalized_weights=_normalized_weights(portfolio_request.factor_inputs),
    )
    first_date = date(2024, 1, 8)
    scores = computed.scores.loc[computed.scores["factor_date"] == first_date].set_index(
        "listing_id"
    )
    targets = computed.targets.loc[computed.targets["rebalance_date"] == first_date]

    expected_high = 1.5 / pd.Series([-1.5, -0.5, 0.5, 1.5]).std(ddof=1)
    assert scores.loc["A", "composite_score"] == pytest.approx(-expected_high)
    assert scores.loc["D", "composite_score"] == pytest.approx(expected_high)
    assert list(targets["listing_id"]) == ["D", "C"]
    assert list(targets["score_rank"]) == [1, 2]
    assert targets["target_weight"].tolist() == pytest.approx([0.45, 0.45])
    assert targets["target_weight"].sum() == pytest.approx(0.9)
    assert computed.summary.loc[0, "cash_reserve_weight"] == pytest.approx(0.1)


def test_future_label_columns_cannot_change_portfolio_outputs() -> None:
    portfolio_request = request()
    sources = _sources()
    labeled_sources = tuple(
        SimpleNamespace(
            signals=source.signals.assign(label_value=999.0),
        )
        for source in sources
    )

    baseline = _compute_target_portfolio(
        request=portfolio_request,
        sources=sources,
        normalized_weights=_normalized_weights(portfolio_request.factor_inputs),
    )
    labeled = _compute_target_portfolio(
        request=portfolio_request,
        sources=labeled_sources,
        normalized_weights=_normalized_weights(portfolio_request.factor_inputs),
    )

    assert labeled.scores.equals(baseline.scores)
    assert labeled.targets.equals(baseline.targets)


def _sources() -> tuple[SimpleNamespace, ...]:
    return (
        _source("momentum-dataset", "momentum_20", [-1.5, -0.5, 0.5, 1.5]),
        _source("reversal-dataset", "reversal_5", [-1.5, -0.5, 0.5, 1.5]),
        _source("volatility-dataset", "volatility_20", [1.5, 0.5, -0.5, -1.5]),
    )


def _source(
    dataset_id: str,
    factor_name: str,
    values: list[float],
) -> SimpleNamespace:
    rows: list[dict[str, object]] = []
    for factor_date in (date(2024, 1, 8), date(2024, 1, 9)):
        for listing_id, value in zip(("A", "B", "C", "D"), values, strict=True):
            rows.append(
                {
                    "dataset_id": dataset_id,
                    "sample_id": "shared-sample",
                    "factor_date": factor_date,
                    "listing_id": listing_id,
                    "symbol": listing_id,
                    "factor_name": factor_name,
                    "factor_available_at": datetime(
                        factor_date.year,
                        factor_date.month,
                        factor_date.day,
                        8,
                        tzinfo=UTC,
                    ),
                    "factor_value": value,
                }
            )
    return SimpleNamespace(
        signals=pd.DataFrame(rows),
    )
