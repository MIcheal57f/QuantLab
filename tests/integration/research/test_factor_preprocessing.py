from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

import ashare_quant.research.factor_preprocessing as preprocessing_module
from ashare_quant.research.factor_preprocessing import (
    DailyPreprocessingStatus,
    FactorPreprocessingBuilder,
    FactorPreprocessingError,
    FactorPreprocessingRequest,
    _compute_preprocessing,
)
from ashare_quant.research.momentum_dataset import BoundMomentumDataset
from tests.integration.data.test_research_sample import COMMIT, CREATED_AT
from tests.integration.research.test_factor_analysis import synthetic_bound_dataset


def preprocessing_request(**overrides: object) -> FactorPreprocessingRequest:
    values: dict[str, object] = {
        "preprocessing_id": "momentum-preprocessing-fixture-m2c",
        "parent_dataset_id": "momentum-fixture-m2a",
        "mad_multiplier": 3.0,
        "epsilon": 1e-12,
        "quantiles": 5,
        "minimum_cross_section_size": 10,
        "minimum_evaluated_dates": 2,
        "factor_higher_is_better": True,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return FactorPreprocessingRequest.model_validate(values)


def test_request_requires_at_least_two_observations_per_quantile() -> None:
    with pytest.raises(ValidationError, match="at least two observations"):
        preprocessing_request(minimum_cross_section_size=9)


def test_mad_winsorization_and_zscore_are_daily_and_auditable(
    tmp_path: Path,
) -> None:
    bound = synthetic_bound_dataset(tmp_path)
    observations = bound.observations.copy()
    target_date = date(2024, 1, 8)
    target = observations["factor_date"] == target_date
    largest = observations.loc[target, "factor_value"].idxmax()
    observations.loc[largest, "factor_value"] = 100.0

    computed = _compute_preprocessing(
        request=preprocessing_request(),
        bound=_with_observations(bound, observations),
    )
    stats = computed.daily_stats.set_index("factor_date").loc[target_date]
    row = computed.processed_observations.loc[
        (computed.processed_observations["factor_date"] == target_date)
        & (computed.processed_observations["raw_factor_value"] == 100.0)
    ].iloc[0]

    assert stats["cross_section_median"] == pytest.approx(5.5)
    assert stats["mad"] == pytest.approx(2.5)
    assert stats["robust_scale"] == pytest.approx(2.5 * 1.4826)
    assert stats["upper_bound"] == pytest.approx(5.5 + 3.0 * 2.5 * 1.4826)
    assert stats["clipped_count"] == 1
    assert stats["processed_mean"] == pytest.approx(0.0, abs=1e-12)
    assert stats["processed_std"] == pytest.approx(1.0, abs=1e-12)
    assert row["raw_factor_value"] == 100.0
    assert row["winsorized_factor_value"] == pytest.approx(stats["upper_bound"])
    assert bool(row["was_clipped"])
    assert row["label_value"] == observations.loc[largest, "label_value"]
    assert row["factor_available_at"] == observations.loc[largest, "factor_available_at"]


def test_zero_mad_date_is_retained_with_explicit_skip(tmp_path: Path) -> None:
    bound = synthetic_bound_dataset(tmp_path)
    observations = bound.observations.copy()
    zero_mad_date = date(2024, 1, 9)
    indexes = observations.index[observations["factor_date"] == zero_mad_date]
    observations.loc[indexes, "factor_value"] = 0.0
    observations.loc[indexes[-1], "factor_value"] = 1.0

    computed = _compute_preprocessing(
        request=preprocessing_request(
            quantiles=4,
            minimum_cross_section_size=8,
        ),
        bound=_with_observations(bound, observations),
    )
    stats = computed.daily_stats.set_index("factor_date").loc[zero_mad_date]
    skipped = computed.processed_observations.loc[
        computed.processed_observations["factor_date"] == zero_mad_date
    ]

    assert stats["status"] == DailyPreprocessingStatus.SKIPPED
    assert stats["reason"] == "ZERO_MAD"
    assert skipped["processed_factor_value"].isna().all()
    assert (skipped["reason"] == "ZERO_MAD").all()
    assert computed.metrics.skipped_preprocessing_dates == 1
    assert computed.metrics.preprocessed_dates == 2


def test_clipped_ties_can_change_rank_ic_and_quantile_membership(
    tmp_path: Path,
) -> None:
    bound = synthetic_bound_dataset(tmp_path)
    observations = bound.observations.copy()
    target_date = date(2024, 1, 8)
    indexes = observations.index[observations["factor_date"] == target_date]
    observations.loc[indexes, "factor_value"] = [
        1.0,
        2.0,
        3.0,
        4.0,
        5.0,
        6.0,
        100.0,
        90.0,
        80.0,
        70.0,
    ]

    computed = _compute_preprocessing(
        request=preprocessing_request(),
        bound=_with_observations(bound, observations),
    )
    comparison = computed.daily_comparison.set_index("factor_date").loc[target_date]

    assert comparison["rank_ic_delta"] != pytest.approx(0.0)
    assert comparison["high_minus_low_delta"] != pytest.approx(0.0)
    assert computed.summary.rank_ic_mean_delta != pytest.approx(0.0)


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bound = synthetic_bound_dataset(tmp_path)
    monkeypatch.setattr(
        preprocessing_module,
        "load_bound_momentum_dataset",
        lambda **_: bound,
    )
    builder = FactorPreprocessingBuilder(
        dataset_root=tmp_path / "parent",
        output_root=tmp_path / "preprocessing",
        clock=lambda: CREATED_AT,
    )
    request = preprocessing_request()

    first = builder.build(request)
    second = builder.build(request)
    with first.daily_stats_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    with pytest.raises(FactorPreprocessingError) as captured:
        builder.build(request)
    assert captured.value.code == "PREPROCESSING_FILE_CHANGED"


def _with_observations(
    bound: BoundMomentumDataset,
    observations: pd.DataFrame,
) -> BoundMomentumDataset:
    return BoundMomentumDataset(
        manifest=bound.manifest,
        manifest_path=bound.manifest_path,
        observations_path=bound.observations_path,
        observations=observations,
    )
