from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

import ashare_quant.acceptance.end_to_end as demo_module
from ashare_quant.acceptance.end_to_end import (
    AcceptanceStatus,
    DemoFactorInput,
    EndToEndDemoBuilder,
    EndToEndDemoError,
    EndToEndDemoRequest,
    _DemoArtifacts,
    load_bound_end_to_end_demo,
)
from ashare_quant.research import FactorSpec

CREATED_AT = datetime(2026, 7, 27, 10, 0, tzinfo=UTC)
SAMPLE_HASH = "a" * 64


def test_demo_publication_is_idempotent_and_detects_tampering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    artifacts = _artifacts(tmp_path, request)
    builder = EndToEndDemoBuilder(
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path,
        clock=lambda: CREATED_AT,
    )
    monkeypatch.setattr(builder, "_build_children", lambda _: artifacts)

    first = builder.build(request)
    second = builder.build(request)
    bound = load_bound_end_to_end_demo(demo_root=tmp_path, demo_id=request.demo_id)

    assert not first.idempotent_reuse
    assert second.idempotent_reuse
    assert bound.summary.status is AcceptanceStatus.PASS
    assert bound.summary.passed_checks == 16
    assert bound.summary.failed_checks == 0
    assert len(bound.acceptance_checks) == 16

    with first.acceptance_checks_path.open("ab") as handle:
        handle.write(b"tampered")
    with pytest.raises(EndToEndDemoError) as captured:
        load_bound_end_to_end_demo(demo_root=tmp_path, demo_id=request.demo_id)
    assert captured.value.code == "END_TO_END_DEMO_FILE_CHANGED"


def test_builder_orchestrates_every_child_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    artifacts = _artifacts(tmp_path, request)
    captured: dict[str, list[object]] = {
        "factors": [],
        "target": [],
        "limits": [],
        "operations": [],
    }
    factors_by_id = {item.manifest.request.dataset_id: item for item in artifacts.factors}
    operations_by_id = {
        item.manifest.request.operations_id: item for item in (*artifacts.normal, *artifacts.strict)
    }

    class FakeFactorBuilder:
        def __init__(self, **_: object) -> None:
            pass

        def build(self, child_request: object) -> SimpleNamespace:
            captured["factors"].append(child_request)
            return SimpleNamespace(idempotent_reuse=False)

    class FakeTargetBuilder:
        def __init__(self, **_: object) -> None:
            pass

        def build(self, child_request: object) -> SimpleNamespace:
            captured["target"].append(child_request)
            return SimpleNamespace(idempotent_reuse=False)

    class FakeLimitBuilder:
        def __init__(self, **_: object) -> None:
            pass

        def build(self, child_request: object) -> SimpleNamespace:
            captured["limits"].append(child_request)
            return SimpleNamespace(idempotent_reuse=False)

    class FakeOperationsBuilder:
        def __init__(self, **_: object) -> None:
            pass

        def run(self, child_request: object) -> SimpleNamespace:
            captured["operations"].append(child_request)
            return SimpleNamespace(daily_run_reused=False, idempotent_reuse=False)

    monkeypatch.setattr(demo_module, "load_bound_research_sample", lambda **_: artifacts.sample)
    monkeypatch.setattr(demo_module, "FactorDatasetBuilder", FakeFactorBuilder)
    monkeypatch.setattr(
        demo_module,
        "load_bound_factor_signals",
        lambda dataset_root, dataset_id: factors_by_id[dataset_id],
    )
    monkeypatch.setattr(demo_module, "TargetPortfolioBuilder", FakeTargetBuilder)
    monkeypatch.setattr(demo_module, "load_bound_target_portfolio", lambda **_: artifacts.target)
    monkeypatch.setattr(demo_module, "PriceLimitBuilder", FakeLimitBuilder)
    monkeypatch.setattr(demo_module, "load_bound_price_limits", lambda **_: artifacts.limits)
    monkeypatch.setattr(demo_module, "DailyOperationsBuilder", FakeOperationsBuilder)
    monkeypatch.setattr(
        demo_module,
        "load_bound_daily_operations",
        lambda operations_root, operations_id: operations_by_id[operations_id],
    )
    builder = EndToEndDemoBuilder(
        sample_root=tmp_path,
        universe_data_root=tmp_path,
        market_data_root=tmp_path,
        output_root=tmp_path,
        clock=lambda: CREATED_AT,
    )

    observed = builder._build_children(request)

    assert observed.sample is artifacts.sample
    assert len(captured["factors"]) == 3
    assert len(captured["target"]) == 1
    assert len(captured["limits"]) == 1
    assert len(captured["operations"]) == 5
    assert captured["operations"][3].pretrade_risk_policy.maximum_single_order_notional_fen == (
        request.strict_maximum_single_order_notional_fen
    )
    assert captured["operations"][4].pretrade_risk_policy.maximum_single_order_notional_fen == (
        request.pretrade_risk_policy.maximum_single_order_notional_fen
    )
    assert not observed.child_artifacts_reused


def _request(**overrides: object) -> EndToEndDemoRequest:
    values: dict[str, object] = {
        "demo_id": "demo-m5a-test",
        "sample_id": "sample-m5a-test",
        "analysis_start": date(2024, 1, 8),
        "analysis_end": date(2024, 1, 31),
        "factors": (
            DemoFactorInput(
                dataset_id="demo-momentum20",
                factor=FactorSpec(kind="momentum", lookback_sessions=20),
                higher_is_better=True,
            ),
            DemoFactorInput(
                dataset_id="demo-reversal5",
                factor=FactorSpec(kind="reversal", lookback_sessions=5),
                higher_is_better=True,
            ),
            DemoFactorInput(
                dataset_id="demo-volatility20",
                factor=FactorSpec(kind="volatility", lookback_sessions=20),
                higher_is_better=False,
            ),
        ),
        "target_portfolio_id": "demo-target-m5a",
        "price_limit_id": "demo-limits-m5a",
        "trading_dates": (
            date(2024, 1, 8),
            date(2024, 1, 9),
            date(2024, 1, 10),
        ),
        "expected_factor_rows": 30,
        "expected_target_position_rows": 15,
        "expected_price_limit_rows": 60,
        "expected_normal_approved_quantity": 1_000,
        "expected_normal_final_equity_fen": 1_005_000,
        "expected_strict_approved_quantity": 500,
        "strict_maximum_single_order_notional_fen": 1_000_000,
        "code_commit": "b" * 40,
    }
    values.update(overrides)
    return EndToEndDemoRequest.model_validate(values)


def _artifacts(tmp_path: Path, request: EndToEndDemoRequest) -> _DemoArtifacts:
    sample_path = tmp_path / "sample-manifest.json"
    sample_path.write_text("sample", encoding="utf-8")
    sample = SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(
                sample_id=request.sample_id,
                warmup_start=date(2024, 1, 1),
            ),
            universe_version=SimpleNamespace(source="baostock"),
            market_version=SimpleNamespace(source="baostock"),
            metrics=SimpleNamespace(market_instruments=20),
            content_hash=lambda: SAMPLE_HASH,
        ),
        manifest_path=sample_path,
    )
    names = ("momentum_20", "reversal_5", "volatility_20")
    factors = tuple(
        _factor(tmp_path, item.dataset_id, name, request.expected_factor_rows)
        for item, name in zip(request.factors, names, strict=True)
    )
    target = _target(tmp_path, request)
    limits = _limits(tmp_path, request)
    normal = (
        _operations(
            tmp_path,
            request,
            "normal",
            0,
            outgoing=_risk_summary(1_000, 1_000, 0),
        ),
        _operations(
            tmp_path,
            request,
            "normal",
            1,
            execution=_execution_summary(1_000),
            quantity=1_000,
        ),
        _operations(
            tmp_path,
            request,
            "normal",
            2,
            quantity=1_000,
            sellable=1_000,
            final_equity=1_005_000,
        ),
    )
    strict = (
        _operations(
            tmp_path,
            request,
            "strict",
            0,
            outgoing=_risk_summary(1_000, 500, 5),
            warning_alerts=5,
        ),
        _operations(
            tmp_path,
            request,
            "strict",
            1,
            execution=_execution_summary(500),
            quantity=500,
            deviations=5,
            warning_alerts=5,
        ),
    )
    return _DemoArtifacts(
        sample=sample,
        factors=factors,
        target=target,
        limits=limits,
        normal=normal,
        strict=strict,
        child_artifacts_reused=False,
    )


def _factor(tmp_path: Path, dataset_id: str, name: str, rows: int) -> SimpleNamespace:
    path = tmp_path / "research_datasets" / dataset_id / "manifest.json"
    _manifest_file(path, dataset_id)
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(dataset_id=dataset_id),
            parent_sample=SimpleNamespace(manifest_content_hash=SAMPLE_HASH),
            factor_metadata=SimpleNamespace(name=name),
            metrics=SimpleNamespace(factor_rows=rows),
            content_hash=lambda value=dataset_id: _content_hash(value),
        ),
        manifest_path=path,
    )


def _target(tmp_path: Path, request: EndToEndDemoRequest) -> SimpleNamespace:
    path = tmp_path / "target_portfolios" / request.target_portfolio_id / "manifest.json"
    _manifest_file(path, request.target_portfolio_id)
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(target_portfolio_id=request.target_portfolio_id),
            metrics=SimpleNamespace(
                target_position_rows=request.expected_target_position_rows,
                generated_rebalance_dates=3,
            ),
            content_hash=lambda: _content_hash(request.target_portfolio_id),
        ),
        manifest_path=path,
    )


def _limits(tmp_path: Path, request: EndToEndDemoRequest) -> SimpleNamespace:
    path = tmp_path / "execution_price_limits" / request.price_limit_id / "manifest.json"
    _manifest_file(path, request.price_limit_id)
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(price_limit_id=request.price_limit_id),
            metrics=SimpleNamespace(
                rows=request.expected_price_limit_rows,
                unsupported_rows=0,
                observed_range_violations=0,
            ),
            content_hash=lambda: _content_hash(request.price_limit_id),
        ),
        manifest_path=path,
    )


def _operations(
    tmp_path: Path,
    request: EndToEndDemoRequest,
    track: str,
    index: int,
    *,
    outgoing: SimpleNamespace | None = None,
    execution: SimpleNamespace | None = None,
    quantity: int = 0,
    sellable: int = 0,
    deviations: int = 0,
    warning_alerts: int = 0,
    final_equity: int = 1_000_000,
) -> SimpleNamespace:
    token = request.trading_dates[index].strftime("%Y%m%d")
    operations_id = f"{request.demo_id}-ops-{track}-{token}"
    path = tmp_path / "paper_operations" / operations_id / "manifest.json"
    _manifest_file(path, operations_id)
    daily_report = SimpleNamespace(
        total_equity_fen=final_equity,
        target_deviations=deviations,
        account_mismatches=0,
        sellable_quantity=sellable,
        total_quantity=quantity,
        locked_quantity=quantity - sellable,
    )
    return SimpleNamespace(
        manifest=SimpleNamespace(
            request=SimpleNamespace(operations_id=operations_id),
            content_hash=lambda: _content_hash(operations_id),
        ),
        manifest_path=path,
        report=SimpleNamespace(
            outgoing_pretrade=outgoing,
            execution=execution,
            daily_report=daily_report,
            warning_alerts=warning_alerts,
            critical_alerts=0,
        ),
    )


def _risk_summary(requested: int, approved: int, scaled: int) -> SimpleNamespace:
    return SimpleNamespace(
        requested_quantity=requested,
        approved_quantity=approved,
        scaled_orders=scaled,
    )


def _execution_summary(filled: int) -> SimpleNamespace:
    return SimpleNamespace(filled_quantity=filled)


def _manifest_file(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def _content_hash(value: str) -> str:
    return (value.encode("utf-8").hex() + "0" * 64)[:64]
