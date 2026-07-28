from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import ashare_quant.dashboard.snapshot as snapshot_module
from ashare_quant.dashboard.snapshot import (
    DashboardConfig,
    DashboardSnapshotBuilder,
    load_dashboard_config,
)


class _Payload(SimpleNamespace):
    def model_dump(self, *, mode: str) -> dict[str, object]:
        assert mode == "json"
        return vars(self).copy()


def test_snapshot_builder_assembles_stable_read_only_view(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary = _Payload(
        demo_id="demo-m6a-test",
        status="PASS",
        code_commit="abc1234",
        sample_id="sample-m2a-test",
        market_source="BAOSTOCK",
        target_portfolio_id="portfolio-m3c-test",
        normal_operations_ids=(),
        strict_operations_ids=(),
        factor_dataset_ids=("momentum-m2", "reversal-m2", "volatility-m2"),
        factor_names=("momentum_20", "reversal_5", "volatility_20"),
        factor_rows=(10, 10, 10),
        target_position_rows=1,
        price_limit_id="limits-m4-test",
        price_limit_rows=1,
        passed_checks=16,
    )
    demo = SimpleNamespace(
        summary=summary,
        manifest=SimpleNamespace(
            created_at=datetime(2026, 7, 29, 1, 0, tzinfo=UTC),
            content_hash=lambda: "a" * 64,
        ),
        acceptance_checks=pd.DataFrame(
            [
                {
                    "sequence": 1,
                    "category": "DATA",
                    "check_name": "BOUND_INPUTS",
                    "status": "PASS",
                }
            ]
        ),
    )
    backtest = SimpleNamespace(
        manifest=SimpleNamespace(
            metrics=_Payload(total_return=-0.03, max_drawdown=0.05),
            content_hash=lambda: "b" * 64,
        ),
        daily_values=pd.DataFrame([{"trading_date": "2024-01-02", "total_equity_fen": 9_700_000}]),
        daily_positions=pd.DataFrame(),
        rebalance_events=pd.DataFrame(),
    )
    target = SimpleNamespace(
        manifest=SimpleNamespace(
            request=_Payload(
                target_portfolio_id="portfolio-m3c-test",
                top_n=5,
                cash_reserve_weight=0.05,
                rebalance_interval_sessions=5,
            ),
            preprocessing_method="MAD_ZSCORE",
            score_method="WEIGHTED_SUM",
            factor_score_components_file=SimpleNamespace(
                relative_path="target_portfolios/components.parquet"
            ),
            rebalance_summary_file=SimpleNamespace(
                relative_path="target_portfolios/rebalance.parquet"
            ),
        ),
        target_positions=pd.DataFrame([{"symbol": "600000.SH", "target_weight": 0.19}]),
        composite_scores=pd.DataFrame([{"symbol": "600000.SH", "composite_score": 1.2}]),
    )
    verified_frames = {
        "target_portfolios/components.parquet": pd.DataFrame(
            [{"factor_name": "momentum_20", "weighted_score_component": 0.4}]
        ),
        "target_portfolios/rebalance.parquet": pd.DataFrame(
            [{"factor_date": "2024-01-02", "selected_count": 1}]
        ),
    }
    monkeypatch.setattr(snapshot_module, "load_bound_end_to_end_demo", lambda **_: demo)
    monkeypatch.setattr(snapshot_module, "load_bound_backtest", lambda **_: backtest)
    monkeypatch.setattr(snapshot_module, "load_bound_target_portfolio", lambda **_: target)
    monkeypatch.setattr(
        snapshot_module,
        "_verified_frame",
        lambda _root, relative_path: verified_frames[str(relative_path)],
    )

    snapshot = DashboardSnapshotBuilder(
        DashboardConfig(
            title="Test Observatory",
            demo_root=tmp_path / "demo",
            demo_id="demo-m6a-test",
            backtest_root=tmp_path / "backtest",
            backtest_id="backtest-m6a-test",
        )
    ).build()

    assert snapshot.meta["snapshotHash"] == snapshot.content_hash()
    assert snapshot.acceptance["categories"] == [{"category": "DATA", "passed": 1, "failed": 0}]
    assert snapshot.backtest["dailyValues"][0]["total_equity_fen"] == 9_700_000
    assert snapshot.tracks["normal"]["summary"]["sessions"] == 0
    assert snapshot.tracks["strict"]["summary"]["filledQuantity"] == 0
    assert len(snapshot.lineage["nodes"]) == 9

    changed_transport_hash = snapshot.model_copy(
        update={"meta": {**snapshot.meta, "snapshotHash": "f" * 64}}
    )
    assert changed_transport_hash.content_hash() == snapshot.content_hash()


def test_dashboard_config_resolves_roots_relative_to_config(tmp_path: Path) -> None:
    config_path = tmp_path / "configs" / "dashboard.json"
    config_path.parent.mkdir()
    config_path.write_text(
        json.dumps(
            {
                "title": "Test Observatory",
                "demo_root": "../runtime/demo",
                "demo_id": "demo-m6a-test",
                "backtest_root": "../runtime/backtest",
                "backtest_id": "backtest-m6a-test",
            }
        ),
        encoding="utf-8",
    )

    config = load_dashboard_config(config_path)

    assert config.demo_root == (tmp_path / "runtime" / "demo").resolve()
    assert config.backtest_root == (tmp_path / "runtime" / "backtest").resolve()
