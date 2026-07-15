"""Run a tiny real BaoStock query without storing market values in Git."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, date, datetime

from ashare_quant.data.baostock_source import BaoStockDataSource


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--code", action="append", required=True)
    args = parser.parse_args()

    data_version = f"baostock-smoke-{args.date:%Y%m%d}"
    result = BaoStockDataSource.from_installed().load_slice(
        codes=tuple(args.code),
        start_date=args.date,
        end_date=args.date,
        data_version=data_version,
        system_available_at=datetime.now(UTC),
    )
    summary = {
        "adjustment_factor_rows": len(result.adjustment_factors),
        "bar_rows": len(result.bars_daily),
        "calendar_rows": len(result.trading_calendar),
        "codes": sorted(result.instruments["source_symbol"].tolist()),
        "data_version": data_version,
        "instrument_rows": len(result.instruments),
        "status_rows": len(result.daily_status),
        "validation": "PASSED",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
