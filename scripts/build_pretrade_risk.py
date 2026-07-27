"""Build one immutable pre-trade risk-approved Broker order batch."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from ashare_quant.execution import (
    PreTradeRiskBuilder,
    PreTradeRiskPolicy,
    PreTradeRiskRequest,
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--pretrade-risk-id", required=True)
    parser.add_argument("--parent-order-plan-id", required=True)
    parser.add_argument("--maximum-single-order-notional-fen", type=int, default=25_000_000)
    parser.add_argument("--minimum-projected-cash-weight", type=float, default=0.02)
    parser.add_argument("--maximum-single-position-weight", type=float, default=0.25)
    parser.add_argument("--maximum-position-count", type=int, default=10)
    parser.add_argument("--disable-scaling", action="store_true")
    parser.add_argument("--slippage-bps", type=int, default=5)
    parser.add_argument("--commission-bps", type=int, default=3)
    parser.add_argument("--minimum-commission-fen", type=int, default=500)
    parser.add_argument("--sell-stamp-tax-bps", type=int, default=5)
    parser.add_argument("--order-root", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--code-commit", default=None)
    args = parser.parse_args()

    request = PreTradeRiskRequest(
        pretrade_risk_id=args.pretrade_risk_id,
        parent_order_plan_id=args.parent_order_plan_id,
        policy=PreTradeRiskPolicy(
            maximum_single_order_notional_fen=args.maximum_single_order_notional_fen,
            minimum_projected_cash_weight=args.minimum_projected_cash_weight,
            maximum_single_position_weight=args.maximum_single_position_weight,
            maximum_position_count=args.maximum_position_count,
            allow_scaling=not args.disable_scaling,
            slippage_bps=args.slippage_bps,
            commission_bps=args.commission_bps,
            minimum_commission_fen=args.minimum_commission_fen,
            sell_stamp_tax_bps=args.sell_stamp_tax_bps,
        ),
        code_commit=args.code_commit or _git_commit(),
    )
    result = PreTradeRiskBuilder(
        order_root=args.order_root,
        output_root=args.output_root,
    ).build(request)
    print(
        json.dumps(
            {
                "pretrade_risk_id": request.pretrade_risk_id,
                "idempotent_reuse": result.idempotent_reuse,
                "manifest": str(result.manifest_path),
                "metrics": result.manifest.metrics.model_dump(mode="json"),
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
