from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import ashare_quant.acceptance.end_to_end as demo_module
from ashare_quant.acceptance.end_to_end import (
    AcceptanceStatus,
    DemoFactorInput,
    EndToEndDemoBuilder,
    _compute_demo,
)
from ashare_quant.execution.pretrade_risk import PreTradeRiskPolicy
from ashare_quant.research import FactorSpec
from tests.integration.acceptance.test_end_to_end import _artifacts, _request


def test_demo_request_requires_three_unique_factors_and_ascending_dates() -> None:
    factor = DemoFactorInput(
        dataset_id="duplicate-factor",
        factor=FactorSpec(kind="momentum", lookback_sessions=20),
        higher_is_better=True,
    )
    with pytest.raises(ValidationError):
        _request(factors=(factor, factor, factor))
    with pytest.raises(ValidationError):
        _request(
            trading_dates=(
                date(2024, 1, 8),
                date(2024, 1, 10),
                date(2024, 1, 9),
            )
        )


def test_failed_baseline_check_sets_demo_status_to_fail(tmp_path: Path) -> None:
    request = _request()
    artifacts = _artifacts(tmp_path, request)
    artifacts.sample.manifest.metrics.market_instruments = 19

    computed = _compute_demo(request=request, artifacts=artifacts)

    failed = computed.checks.loc[computed.checks["status"] == AcceptanceStatus.FAIL.value]
    assert computed.summary.status is AcceptanceStatus.FAIL
    assert computed.summary.failed_checks == 1
    assert failed.iloc[0]["check_name"] == "FIXED_SAMPLE_SIZE"


def test_strict_track_inherits_policy_after_first_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests: list[object] = []

    class FakeOperationsBuilder:
        def __init__(self, **_: object) -> None:
            pass

        def run(self, request: object) -> SimpleNamespace:
            requests.append(request)
            return SimpleNamespace(daily_run_reused=False, idempotent_reuse=False)

    monkeypatch.setattr(demo_module, "DailyOperationsBuilder", FakeOperationsBuilder)
    monkeypatch.setattr(
        demo_module,
        "load_bound_daily_operations",
        lambda operations_root, operations_id: SimpleNamespace(operations_id=operations_id),
    )
    request = _request()
    strict = PreTradeRiskPolicy(maximum_single_order_notional_fen=1_000_000)
    builder = EndToEndDemoBuilder(
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path,
    )

    bound, reused = builder._run_track(
        request=request,
        track="strict",
        dates=request.trading_dates,
        first_policy=strict,
    )

    assert len(bound) == 3
    assert reused == (False, False, False)
    assert requests[0].pretrade_risk_policy == strict
    assert requests[0].parent_daily_run_id is None
    assert requests[1].pretrade_risk_policy == PreTradeRiskPolicy()
    assert requests[1].parent_daily_run_id == "demo-m5a-test-strict-20240108"
    assert requests[2].parent_daily_run_id == "demo-m5a-test-strict-20240109"
