from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.baostock_source import BaoStockDataSlice
from ashare_quant.data.chunked_ingestion import (
    BaoStockChunkedIngestionRequest,
    BaoStockChunkedIngestionRunner,
    ChunkedIngestionRunSnapshot,
)
from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.evidence import (
    EvidenceStatus,
    ProviderEvidenceSink,
    ProviderRequestEvidence,
)
from ashare_quant.data.ingestion import IngestionRunError, IngestionState
from ashare_quant.data.publisher import FrameBatchPublisher
from ashare_quant.data.schema import get_schema

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1"
NOW = datetime(2024, 1, 3, 8, tzinfo=UTC)
VERSION = "v20240103-chunked-ingestion"
RUN_ID = "baostock-chunked-test"


def request(**overrides: object) -> BaoStockChunkedIngestionRequest:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "data_version": VERSION,
        "codes": ("sh.600000", "sz.000001"),
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 2),
        "chunk_size": 1,
        "code_commit": "c" * 40,
    }
    values.update(overrides)
    return BaoStockChunkedIngestionRequest.model_validate(values)


class ChunkSource:
    def __init__(self, *, sink: ProviderEvidenceSink, owner: ChunkFactory) -> None:
        self.sink = sink
        self.owner = owner

    def load_slice(
        self,
        *,
        codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        data_version: str,
        system_available_at: datetime,
    ) -> BaoStockDataSlice:
        self.owner.calls.append(codes)
        self.sink.record(
            ProviderRequestEvidence(
                endpoint="query_history_k_data_plus",
                request_args=(codes[0],),
                request_kwargs={
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                },
                started_at=system_available_at,
                finished_at=system_available_at,
                status=EvidenceStatus.SUCCESS,
                fields=("date", "code"),
                rows=((start_date.isoformat(), codes[0]),),
            )
        )
        if self.owner.fail_next:
            self.owner.fail_next = False
            raise IngestionRunError("PROVIDER_ERROR", "simulated outage")
        return normalized_slice(
            codes=codes,
            data_version=data_version,
            fetched_at=system_available_at,
        )


class ChunkFactory:
    def __init__(self, *, fail_on_call: int | None = None) -> None:
        self.fail_on_call = fail_on_call
        self.fail_next = False
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, sink: ProviderEvidenceSink) -> ChunkSource:
        if self.fail_on_call is not None and len(self.calls) + 1 == self.fail_on_call:
            self.fail_next = True
        return ChunkSource(sink=sink, owner=self)


class AdvancingClock:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> datetime:
        value = NOW + timedelta(seconds=self.calls)
        self.calls += 1
        return value


def test_chunked_runner_resumes_completed_symbol_chunks(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    factory = ChunkFactory(fail_on_call=2)
    runner = BaoStockChunkedIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=AdvancingClock(),
    )

    with pytest.raises(IngestionRunError, match="PROVIDER_ERROR"):
        runner.run(request())

    failed_state = ChunkedIngestionRunSnapshot.model_validate_json(
        (data_root / "ingestion_runs" / RUN_ID / "state.json").read_text(encoding="utf-8")
    )
    assert failed_state.state is IngestionState.FAILED
    assert failed_state.completed_chunks == (1,)
    assert len(factory.calls) == 2

    result = runner.run(request())

    assert result.attempt == 1
    assert not result.idempotent_reuse
    assert result.manifest.row_counts["bars_daily"] == 4
    assert len(factory.calls) == 3
    assert (
        data_root
        / "ingestion_runs"
        / RUN_ID
        / "attempt=0001"
        / "chunks"
        / "chunk=0001"
        / "manifest.json"
    ).is_file()
    assert (
        data_root
        / "ingestion_runs"
        / RUN_ID
        / "attempt=0001"
        / "chunks"
        / "chunk=0002"
        / "manifest.json"
    ).is_file()

    reused = runner.run(request())
    assert reused.idempotent_reuse
    assert len(factory.calls) == 3


def test_chunked_runner_rejects_tampered_chunk_checkpoint(tmp_path: Path) -> None:
    class StopPublisher(FrameBatchPublisher):
        def publish(self, request):  # type: ignore[no-untyped-def]
            raise RuntimeError("stop after checkpoints")

    data_root = tmp_path / "data"
    factory = ChunkFactory()
    runner = BaoStockChunkedIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        publisher=StopPublisher(data_root=data_root),
        clock=lambda: NOW,
    )
    with pytest.raises(RuntimeError, match="stop after checkpoints"):
        runner.run(request())

    checkpoint = (
        data_root
        / "ingestion_runs"
        / RUN_ID
        / "attempt=0001"
        / "chunks"
        / "chunk=0001"
        / "bars_daily.parquet"
    )
    checkpoint.write_bytes(checkpoint.read_bytes() + b"tamper")

    with pytest.raises(IngestionRunError, match="CHUNK_CHECKPOINT_TAMPERED"):
        BaoStockChunkedIngestionRunner(
            data_root=data_root,
            source_factory=factory,
            clock=lambda: NOW,
        ).run(request())
    assert len(factory.calls) == 2


def normalized_slice(
    *,
    codes: tuple[str, ...],
    data_version: str,
    fetched_at: datetime,
) -> BaoStockDataSlice:
    adapter = ContractCsvAdapter()
    frames = {
        table_name: adapter.read(
            table_name=table_name,
            source=FIXTURE_DIR / f"{table_name}.csv",
        )
        for table_name in ("instruments", "trading_calendar", "bars_daily", "daily_status")
    }
    ids = {
        "sh.600000": "SSE:600000:19991110",
        "sz.000001": "SZSE:000001:19910403",
    }
    selected_ids = {ids[code] for code in codes}
    frames["instruments"] = frames["instruments"].loc[
        frames["instruments"]["listing_id"].isin(selected_ids)
    ].reset_index(drop=True)
    frames["bars_daily"] = frames["bars_daily"].loc[
        frames["bars_daily"]["listing_id"].isin(selected_ids)
    ].reset_index(drop=True)
    frames["daily_status"] = frames["daily_status"].loc[
        frames["daily_status"]["listing_id"].isin(selected_ids)
    ].reset_index(drop=True)
    for frame in frames.values():
        frame.loc[:, "data_version"] = data_version
        if "source" in frame:
            frame.loc[:, "source"] = "baostock"
    frames["trading_calendar"].loc[:, "market_available_at"] = fetched_at
    frames["trading_calendar"].loc[:, "system_available_at"] = fetched_at
    factors = pd.DataFrame(
        [
            {
                "listing_id": listing_id,
                "effective_date": row["list_date"],
                "adj_factor": 1.0,
                "market_available_at": row["market_available_at"],
                "system_available_at": NOW,
                "source": "baostock",
                "data_version": data_version,
            }
            for row in frames["instruments"].to_dict("records")
            for listing_id in [row["listing_id"]]
        ],
        columns=get_schema("adjustment_factors").column_names,
    )
    return BaoStockDataSlice(
        instruments=frames["instruments"],
        trading_calendar=frames["trading_calendar"],
        bars_daily=frames["bars_daily"],
        daily_status=frames["daily_status"],
        adjustment_factors=factors,
    )
