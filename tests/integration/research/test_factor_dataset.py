from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.research.factor_analysis import (
    FactorAnalysisBuilder,
    FactorAnalysisError,
    FactorAnalysisRequest,
)
from ashare_quant.research.factor_dataset import (
    FactorDatasetBuilder,
    FactorDatasetError,
    FactorDatasetRequest,
    load_bound_factor_dataset,
)
from ashare_quant.research.factor_definitions import FactorKind
from tests.integration.data.test_research_sample import COMMIT, CREATED_AT
from tests.integration.research.test_momentum_dataset import (
    dataset_request,
    prepared_dataset_builder,
)


def generic_request(**overrides: object) -> FactorDatasetRequest:
    values: dict[str, object] = {
        "dataset_id": "reversal-fixture-m2d",
        "sample_id": "m1j-fixture-sample",
        "analysis_start": date(2024, 1, 8),
        "analysis_end": date(2024, 1, 12),
        "factor": {
            "kind": FactorKind.REVERSAL,
            "lookback_sessions": 2,
        },
        "label_start_offset_sessions": 1,
        "label_end_offset_sessions": 2,
        "code_commit": COMMIT,
    }
    values.update(overrides)
    return FactorDatasetRequest.model_validate(values)


def test_generic_builder_publishes_reversal_with_same_time_contract(tmp_path: Path) -> None:
    builder = generic_builder(tmp_path)

    result = builder.build(generic_request())
    factors = pd.read_parquet(result.factor_values_path)
    observations = pd.read_parquet(result.observations_path)
    first_listing = factors["listing_id"].iloc[0]
    row = factors.loc[
        (factors["listing_id"] == first_listing) & (factors["factor_date"] == date(2024, 1, 8))
    ].iloc[0]

    assert result.manifest.research_schema_version == "2"
    assert result.manifest.factor_metadata.name == "reversal_2"
    assert result.manifest.factor_metadata.formula_version == "1"
    assert row["lag_date"] == date(2024, 1, 4)
    assert row["factor_value"] == pytest.approx(-(14.0 / 12.0 - 1.0))
    assert (observations["factor_name"] == "reversal_2").all()
    assert (observations["label_start_date"] > observations["factor_date"]).all()
    assert (observations["label_available_at"] > observations["factor_available_at"]).all()


def test_generic_loader_accepts_legacy_momentum_and_v2_reversal(tmp_path: Path) -> None:
    legacy_builder, _ = prepared_dataset_builder(tmp_path / "legacy")
    legacy = legacy_builder.build(dataset_request())
    reversal_builder = generic_builder(tmp_path / "generic")
    generic = reversal_builder.build(generic_request())

    bound_legacy = load_bound_factor_dataset(
        dataset_root=legacy_builder.output_root,
        dataset_id=legacy.manifest.request.dataset_id,
    )
    bound_generic = load_bound_factor_dataset(
        dataset_root=reversal_builder.output_root,
        dataset_id=generic.manifest.request.dataset_id,
    )

    assert bound_legacy.manifest.research_schema_version == "1"
    assert bound_generic.manifest.research_schema_version == "2"
    assert set(bound_legacy.observations["factor_name"]) == {"momentum_2"}
    assert set(bound_generic.observations["factor_name"]) == {"reversal_2"}


def test_generic_publication_is_idempotent_and_detects_tampering(tmp_path: Path) -> None:
    builder = generic_builder(tmp_path)
    request = generic_request()

    first = builder.build(request)
    second = builder.build(request)
    with first.observations_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    with pytest.raises(FactorDatasetError) as captured:
        builder.build(request)
    assert captured.value.code == "RESEARCH_FILE_CHANGED"


def test_analysis_direction_must_match_registered_factor(tmp_path: Path) -> None:
    builder = generic_builder(tmp_path)
    result = builder.build(generic_request())
    analysis_builder = FactorAnalysisBuilder(
        dataset_root=builder.output_root,
        output_root=tmp_path / "analysis",
        clock=lambda: CREATED_AT,
    )

    with pytest.raises(FactorAnalysisError) as captured:
        analysis_builder.build(
            FactorAnalysisRequest(
                analysis_id="wrong-direction-fixture",
                parent_dataset_id=result.manifest.request.dataset_id,
                quantiles=2,
                minimum_cross_section_size=4,
                minimum_evaluated_dates=2,
                factor_higher_is_better=False,
                code_commit=COMMIT,
            )
        )

    assert captured.value.code == "FACTOR_DIRECTION_MISMATCH"


def generic_builder(tmp_path: Path) -> FactorDatasetBuilder:
    legacy_builder, _ = prepared_dataset_builder(tmp_path)
    return FactorDatasetBuilder(
        sample_root=legacy_builder.sample_root,
        universe_data_root=legacy_builder.universe_data_root,
        market_data_root=legacy_builder.market_data_root,
        output_root=tmp_path / "generic-research",
        clock=lambda: CREATED_AT,
    )
