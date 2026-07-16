from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

import ashare_quant.research.factor_analysis as factor_analysis_module
from ashare_quant.research.factor_analysis import (
    DailyEvaluationStatus,
    FactorAnalysisBuilder,
    FactorAnalysisError,
    FactorAnalysisRequest,
    _rank_and_quantize,
    compute_factor_evaluation,
)
from ashare_quant.research.momentum_dataset import BoundMomentumDataset
from tests.integration.data.test_research_sample import COMMIT, CREATED_AT
from tests.integration.research.test_momentum_dataset import (
    dataset_request,
    prepared_dataset_builder,
)


def analysis_request(**overrides: object) -> FactorAnalysisRequest:
    values: dict[str, object] = {
        "analysis_id": "factor-analysis-fixture-m2b",
        "parent_dataset_id": "momentum-fixture-m2a",
        "quantiles": 5,
        "minimum_cross_section_size": 10,
        "minimum_evaluated_dates": 2,
        "factor_higher_is_better": True,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return FactorAnalysisRequest.model_validate(values)


def test_request_requires_at_least_two_observations_per_quantile() -> None:
    with pytest.raises(ValidationError, match="at least two observations"):
        analysis_request(minimum_cross_section_size=9)


def test_rank_ic_quantiles_and_skipped_date_are_explicit(tmp_path: Path) -> None:
    bound = synthetic_bound_dataset(tmp_path)

    computed = compute_factor_evaluation(request=analysis_request(), bound=bound)
    daily = computed.daily_metrics.set_index("factor_date")
    statuses = computed.daily_status.set_index("factor_date")

    assert daily.loc[date(2024, 1, 8), "rank_ic"] == pytest.approx(-1.0)
    assert daily.loc[date(2024, 1, 9), "rank_ic"] == pytest.approx(1.0)
    assert computed.summary.rank_ic_mean == pytest.approx(0.0)
    assert computed.summary.rank_ic_positive_ratio == pytest.approx(0.5)
    assert computed.summary.rank_icir_unannualized == pytest.approx(0.0)
    assert computed.summary.preferred_minus_avoided_mean_return == pytest.approx(0.0)
    assert computed.metrics.ranked_observation_rows == 20
    assert computed.metrics.daily_quantile_rows == 10
    assert computed.metrics.skipped_dates == 1
    assert statuses.loc[date(2024, 1, 10), "status"] == DailyEvaluationStatus.SKIPPED
    assert statuses.loc[date(2024, 1, 10), "reason"] == "INSUFFICIENT_CROSS_SECTION"
    assert set(computed.ranked_observations.groupby("factor_date").size()) == {10}
    assert set(computed.ranked_observations.groupby(["factor_date", "quantile"]).size()) == {2}


def test_average_ranks_and_listing_id_make_quantile_ties_deterministic() -> None:
    group = (
        synthetic_observations().loc[lambda frame: frame["factor_date"] == date(2024, 1, 8)].copy()
    )
    ordered_ids = sorted(group["listing_id"])
    lower_id = ordered_ids[1]
    higher_id = ordered_ids[2]
    group.loc[group["listing_id"] == lower_id, "factor_value"] = 2.0
    group.loc[group["listing_id"] == higher_id, "factor_value"] = 2.0

    ranked = _rank_and_quantize(request=analysis_request(), group=group)
    tied = ranked.loc[ranked["listing_id"].isin([lower_id, higher_id])].set_index("listing_id")

    assert tied.loc[lower_id, "factor_rank"] == pytest.approx(2.5)
    assert tied.loc[higher_id, "factor_rank"] == pytest.approx(2.5)
    assert tied.loc[lower_id, "quantile"] == 1
    assert tied.loc[higher_id, "quantile"] == 2


def test_lower_is_better_reverses_only_the_preferred_spread(tmp_path: Path) -> None:
    bound = synthetic_bound_dataset(tmp_path)

    higher = compute_factor_evaluation(request=analysis_request(), bound=bound)
    lower = compute_factor_evaluation(
        request=analysis_request(
            analysis_id="factor-analysis-lower-m2b",
            factor_higher_is_better=False,
        ),
        bound=bound,
    )

    assert lower.daily_metrics["rank_ic"].equals(higher.daily_metrics["rank_ic"])
    assert lower.daily_metrics["high_minus_low_return"].equals(
        higher.daily_metrics["high_minus_low_return"]
    )
    assert lower.daily_metrics["preferred_minus_avoided_return"].equals(
        -higher.daily_metrics["preferred_minus_avoided_return"]
    )


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = synthetic_bound_dataset(tmp_path)
    monkeypatch.setattr(
        factor_analysis_module,
        "load_bound_momentum_dataset",
        lambda **_: bound,
    )
    builder = FactorAnalysisBuilder(
        dataset_root=tmp_path / "parent",
        output_root=tmp_path / "analysis",
        clock=lambda: CREATED_AT,
    )
    request = analysis_request()

    first = builder.build(request)
    second = builder.build(request)
    with first.daily_metrics_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    with pytest.raises(FactorAnalysisError) as captured:
        builder.build(request)
    assert captured.value.code == "FACTOR_ANALYSIS_FILE_CHANGED"


def synthetic_bound_dataset(tmp_path: Path) -> BoundMomentumDataset:
    momentum_builder, _ = prepared_dataset_builder(tmp_path)
    parent = momentum_builder.build(dataset_request())
    return BoundMomentumDataset(
        manifest=parent.manifest,
        manifest_path=parent.manifest_path,
        observations_path=parent.observations_path,
        observations=synthetic_observations(),
    )


def synthetic_observations() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    factor_dates = (date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10))
    counts = (10, 10, 8)
    for date_index, (factor_date, count) in enumerate(zip(factor_dates, counts, strict=True)):
        for index in range(count):
            factor_value = float(index + 1)
            label_value = float(10 - index) / 100.0 if date_index == 0 else float(index + 1) / 100.0
            rows.append(
                {
                    "dataset_id": "momentum-fixture-m2a",
                    "sample_id": "m1j-fixture-sample",
                    "factor_date": factor_date,
                    "listing_id": f"SSE:{600000 + index}:20000101",
                    "symbol": f"{600000 + index}.SH",
                    "factor_name": "momentum_2",
                    "factor_value": factor_value,
                    "factor_available_at": datetime.combine(
                        factor_date,
                        datetime.min.time(),
                        tzinfo=UTC,
                    )
                    + timedelta(hours=8),
                    "label_name": "forward_return_t1_t2",
                    "label_value": label_value,
                    "label_start_date": factor_date + timedelta(days=1),
                    "label_end_date": factor_date + timedelta(days=2),
                    "label_available_at": datetime.combine(
                        factor_date + timedelta(days=2),
                        datetime.min.time(),
                        tzinfo=UTC,
                    )
                    + timedelta(hours=8),
                }
            )
    return pd.DataFrame(rows)
