from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.research_sample import (
    BoundResearchSample,
    ResearchSampleBuilder,
    load_bound_research_sample,
)
from ashare_quant.research.momentum_dataset import (
    MomentumDatasetBuilder,
    MomentumDatasetError,
    MomentumDatasetRequest,
    _compute_dataset,
    load_bound_momentum_dataset,
)
from tests.integration.data.test_research_sample import (
    COMMIT,
    CREATED_AT,
    publish_market,
    publish_universe,
)
from tests.integration.data.test_research_sample import (
    request as sample_request,
)


def dataset_request(**overrides: object) -> MomentumDatasetRequest:
    values: dict[str, object] = {
        "dataset_id": "momentum-fixture-m2a",
        "sample_id": "m1j-fixture-sample",
        "analysis_start": date(2024, 1, 8),
        "analysis_end": date(2024, 1, 12),
        "momentum_lookback_sessions": 2,
        "label_start_offset_sessions": 1,
        "label_end_offset_sessions": 2,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return MomentumDatasetRequest.model_validate(values)


def test_factor_and_label_use_explicit_market_sessions(tmp_path: Path) -> None:
    builder, _ = prepared_dataset_builder(tmp_path)

    result = builder.build(dataset_request())
    factors = pd.read_parquet(result.factor_values_path)
    labels = pd.read_parquet(result.labels_path)
    observations = pd.read_parquet(result.observations_path)
    first_listing = factors["listing_id"].iloc[0]
    factor = factors.loc[
        (factors["listing_id"] == first_listing) & (factors["factor_date"] == date(2024, 1, 8))
    ].iloc[0]
    label = labels.loc[
        (labels["listing_id"] == first_listing) & (labels["factor_date"] == date(2024, 1, 8))
    ].iloc[0]

    assert factor["lag_date"] == date(2024, 1, 4)
    assert factor["factor_name"] == "momentum_2"
    assert factor["factor_value"] == pytest.approx(14.0 / 12.0 - 1.0)
    assert label["label_name"] == "forward_return_t1_t2"
    assert label["label_start_date"] == date(2024, 1, 9)
    assert label["label_end_date"] == date(2024, 1, 10)
    assert label["label_value"] == pytest.approx(16.0 / 15.0 - 1.0)
    assert (observations["label_start_date"] > observations["factor_date"]).all()
    assert (observations["label_available_at"] > observations["factor_available_at"]).all()
    assert result.manifest.metrics.factor_rows == 10
    assert result.manifest.metrics.label_rows == 6
    assert result.manifest.metrics.observation_rows == 6


def test_suspended_lag_session_is_not_replaced_by_an_older_bar(tmp_path: Path) -> None:
    _, bound = prepared_dataset_builder(tmp_path)
    listing_id = bound.selected_instruments["listing_id"].iloc[0]
    market = bound.market_version.frames
    lag_date = date(2024, 1, 4)
    market["bars_daily"] = (
        market["bars_daily"]
        .loc[
            ~(
                (market["bars_daily"]["listing_id"] == listing_id)
                & (market["bars_daily"]["trading_date"] == lag_date)
            )
        ]
        .reset_index(drop=True)
    )
    market["daily_status"].loc[
        (market["daily_status"]["listing_id"] == listing_id)
        & (market["daily_status"]["trading_date"] == lag_date),
        "is_suspended",
    ] = True

    computed = _compute_dataset(request=dataset_request(), bound=bound)
    row = computed.factors.loc[
        (computed.factors["listing_id"] == listing_id)
        & (computed.factors["factor_date"] == date(2024, 1, 8))
    ].iloc[0]

    assert row["lag_date"] == lag_date
    assert pd.isna(row["lag_adjusted_close"])
    assert pd.isna(row["factor_value"])
    assert not row["eligible"]


def test_dynamic_universe_membership_filters_after_effective_end(tmp_path: Path) -> None:
    _, bound = prepared_dataset_builder(tmp_path)
    listing_id = bound.selected_instruments["listing_id"].iloc[0]
    memberships = bound.universe_version.frames["universe_memberships"]
    memberships.loc[memberships["listing_id"] == listing_id, "effective_to"] = date(
        2024,
        1,
        9,
    )

    computed = _compute_dataset(request=dataset_request(), bound=bound)
    before_exit = computed.factors.loc[
        (computed.factors["listing_id"] == listing_id)
        & (computed.factors["factor_date"] == date(2024, 1, 9))
    ].iloc[0]
    after_exit = computed.factors.loc[
        (computed.factors["listing_id"] == listing_id)
        & (computed.factors["factor_date"] == date(2024, 1, 10))
    ].iloc[0]

    assert before_exit["universe_member"]
    assert before_exit["eligible"]
    assert not after_exit["universe_member"]
    assert not after_exit["eligible"]
    assert not (
        (computed.observations["listing_id"] == listing_id)
        & (computed.observations["factor_date"] == date(2024, 1, 10))
    ).any()


def test_publication_is_idempotent_and_detects_tampering(tmp_path: Path) -> None:
    builder, _ = prepared_dataset_builder(tmp_path)
    request = dataset_request()

    first = builder.build(request)
    second = builder.build(request)
    with first.factor_values_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    with pytest.raises(MomentumDatasetError) as captured:
        builder.build(request)
    assert captured.value.code == "RESEARCH_FILE_CHANGED"


def test_analysis_cannot_precede_bound_sample_selection(tmp_path: Path) -> None:
    builder, _ = prepared_dataset_builder(tmp_path)

    with pytest.raises(MomentumDatasetError) as captured:
        builder.build(dataset_request(analysis_start=date(2024, 1, 5)))

    assert captured.value.code == "ANALYSIS_PRECEDES_SAMPLE_SELECTION"


def test_bound_dataset_loader_verifies_every_published_file(tmp_path: Path) -> None:
    builder, _ = prepared_dataset_builder(tmp_path)
    result = builder.build(dataset_request())

    loaded = load_bound_momentum_dataset(
        dataset_root=builder.output_root,
        dataset_id=dataset_request().dataset_id,
    )
    with result.observations_path.open("ab") as handle:
        handle.write(b"tampered")

    assert len(loaded.observations) == result.manifest.metrics.observation_rows
    with pytest.raises(MomentumDatasetError) as captured:
        load_bound_momentum_dataset(
            dataset_root=builder.output_root,
            dataset_id=dataset_request().dataset_id,
        )
    assert captured.value.code == "RESEARCH_FILE_CHANGED"


def prepared_dataset_builder(
    tmp_path: Path,
) -> tuple[MomentumDatasetBuilder, BoundResearchSample]:
    universe_root = tmp_path / "universe"
    market_root = tmp_path / "market"
    sample_root = tmp_path / "samples"
    output_root = tmp_path / "research"
    publish_universe(universe_root)
    sample_builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=sample_root,
        clock=lambda: CREATED_AT,
    )
    selected = sample_builder.select(sample_request())
    publish_market(market_root, selected)
    sample_builder.build(sample_request())
    bound = load_bound_research_sample(
        sample_root=sample_root,
        sample_id=sample_request().sample_id,
        universe_data_root=universe_root,
        market_data_root=market_root,
    )
    return (
        MomentumDatasetBuilder(
            sample_root=sample_root,
            universe_data_root=universe_root,
            market_data_root=market_root,
            output_root=output_root,
            clock=lambda: CREATED_AT,
        ),
        bound,
    )
