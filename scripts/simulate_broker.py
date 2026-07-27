"""Simulate immutable execution outcomes for one verified order plan."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from ashare_quant.execution import BrokerSimulationRequest, BrokerSimulator


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--broker-run-id", required=True)
    parser.add_argument("--parent-order-plan-id", required=True)
    parser.add_argument("--parent-price-limit-id", required=True)
    parser.add_argument("--parent-pretrade-risk-id", default=None)
    parser.add_argument("--slippage-bps", type=int, default=5)
    parser.add_argument("--commission-bps", type=int, default=3)
    parser.add_argument("--minimum-commission-fen", type=int, default=500)
    parser.add_argument("--sell-stamp-tax-bps", type=int, default=5)
    parser.add_argument("--order-root", required=True, type=Path)
    parser.add_argument("--price-limit-root", required=True, type=Path)
    parser.add_argument("--sample-root", required=True, type=Path)
    parser.add_argument("--universe-data-root", required=True, type=Path)
    parser.add_argument("--market-data-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--risk-root", type=Path, default=None)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = BrokerSimulationRequest(
        broker_run_id=args.broker_run_id,
        parent_order_plan_id=args.parent_order_plan_id,
        parent_price_limit_id=args.parent_price_limit_id,
        parent_pretrade_risk_id=args.parent_pretrade_risk_id,
        slippage_bps=args.slippage_bps,
        commission_bps=args.commission_bps,
        minimum_commission_fen=args.minimum_commission_fen,
        sell_stamp_tax_bps=args.sell_stamp_tax_bps,
        code_commit=args.code_commit or _git_commit(),
    )
    result = BrokerSimulator(
        order_root=args.order_root,
        price_limit_root=args.price_limit_root,
        sample_root=args.sample_root,
        universe_data_root=args.universe_data_root,
        market_data_root=args.market_data_root,
        output_root=args.output_root,
        risk_root=args.risk_root,
    ).simulate(request)
    print(
        json.dumps(
            {
                "broker_run_id": request.broker_run_id,
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
                "parent_order_plan_id": request.parent_order_plan_id,
                "parent_price_limit_id": request.parent_price_limit_id,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )


def _git_commit() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    )
    return completed.stdout.strip()


if __name__ == "__main__":
    main()
