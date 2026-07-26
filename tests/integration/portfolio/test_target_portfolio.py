from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ashare_quant.portfolio import (
    TargetPortfolioBuilder,
    TargetPortfolioError,
)
from tests.integration.data.test_research_sample import CREATED_AT
from tests.unit.portfolio.test_target_portfolio import _sources, request


def test_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sources = {}
    for index, source in enumerate(_sources()):
        dataset_id = request().factor_inputs[index].dataset_id
        manifest_path = tmp_path / f"{dataset_id}.json"
        manifest_path.write_text(dataset_id, encoding="utf-8")
        source.manifest = SimpleNamespace()
        source.manifest.request_hash = chr(ord("a") + index) * 64
        source.manifest.factor_values_file = SimpleNamespace(sha256=chr(ord("d") + index) * 64)
        source.manifest.metrics = SimpleNamespace(factor_name=source.signals["factor_name"].iloc[0])
        source.manifest.content_hash = lambda index=index: chr(ord("1") + index) * 64
        source.manifest_path = manifest_path
        sources[dataset_id] = source

    builder = TargetPortfolioBuilder(
        dataset_roots=(tmp_path,),
        output_root=tmp_path / "portfolio",
        clock=lambda: CREATED_AT,
    )
    monkeypatch.setattr(builder, "_load_source", lambda preprocessing_id: sources[preprocessing_id])

    first = builder.build(request())
    second = builder.build(request())
    with first.target_positions_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert first.manifest.metrics.generated_rebalance_dates == 2
    assert first.manifest.metrics.target_position_rows == 4
    with pytest.raises(TargetPortfolioError) as captured:
        builder.build(request())
    assert captured.value.code == "TARGET_PORTFOLIO_FILE_CHANGED"
