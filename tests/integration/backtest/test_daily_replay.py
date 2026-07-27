from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.backtest.daily_replay as replay_module
from ashare_quant.backtest import BacktestBuilder, BacktestError, load_bound_backtest
from tests.unit.backtest.test_daily_replay import _cycle, _sample, request

CREATED_AT = datetime(2026, 7, 27, 2, 0, tzinfo=UTC)


def test_publication_is_complete_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_root = tmp_path / "output"
    target_path = tmp_path / "target-manifest.json"
    target_path.write_text("target", encoding="utf-8")
    target = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(target_portfolio_id="top1-weekly-m3a"),
            request_hash="a" * 64,
            target_positions_file=SimpleNamespace(sha256="b" * 64),
            content_hash=lambda: "c" * 64,
        ),
        manifest_path=target_path,
        composite_scores=pd.DataFrame(
            {"factor_date": [request().analysis_start], "sample_id": ["shared-sample"]}
        ),
    )
    limit_path = tmp_path / "limit-manifest.json"
    limit_path.write_text("limits", encoding="utf-8")
    sample_hash = "f" * 64
    limits = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                price_limit_id="sample-limits-m3c",
                start_date=request().analysis_start,
                end_date=request().analysis_end,
            ),
            request_hash="d" * 64,
            price_limits_file=SimpleNamespace(sha256="e" * 64),
            parent_sample=SimpleNamespace(manifest_content_hash=sample_hash),
            content_hash=lambda: "1" * 64,
        ),
        manifest_path=limit_path,
    )
    sample = _sample(
        pd.DataFrame(
            {
                "listing_id": ["AAA"],
                "trading_date": [request().analysis_start.replace(day=9)],
                "close": [10.0],
            }
        )
    )
    sample.manifest = SimpleNamespace(content_hash=lambda: sample_hash)
    cycle = _cycle(output_root)
    monkeypatch.setattr(replay_module, "load_bound_target_portfolio", lambda **_: target)
    monkeypatch.setattr(replay_module, "load_bound_price_limits", lambda **_: limits)
    monkeypatch.setattr(replay_module, "load_bound_research_sample", lambda **_: sample)
    builder = BacktestBuilder(
        target_root=tmp_path,
        price_limit_root=tmp_path,
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=output_root,
        clock=lambda: CREATED_AT,
    )
    monkeypatch.setattr(builder, "_run_cycles", lambda **_: (cycle,))

    first = builder.build(request())
    second = builder.build(request())
    bound = load_bound_backtest(
        backtest_root=output_root,
        backtest_id=request().backtest_id,
    )
    with first.daily_values_path.open("ab") as handle:
        handle.write(b"tampered")

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert len(bound.daily_values) == 3
    assert len(bound.daily_positions) == 2
    assert bound.manifest.daily_positions_file.min_date == request().analysis_start.replace(day=9)
    with pytest.raises(BacktestError) as captured:
        builder.build(request())
    assert captured.value.code == "BACKTEST_FILE_CHANGED"
