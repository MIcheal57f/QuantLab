from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.baostock_source import BaoStockDataSlice
from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.evidence import (
    EvidenceStatus,
    ProviderEvidenceSink,
    ProviderRequestEvidence,
)
from ashare_quant.data.ingestion import (
    BaoStockIngestionRequest,
    BaoStockIngestionRunner,
    IngestionRunError,
    IngestionRunSnapshot,
    IngestionState,
)
from ashare_quant.data.publisher import FrameBatchPublisher
from ashare_quant.data.schema import get_schema

FIXTURE_DIR = Path(__file__).parents[2] / "fixtures" / "data" / "contract_csv_v1"
NOW = datetime(2024, 1, 3, 8, tzinfo=UTC)
VERSION = "v20240103-ingestion"
RUN_ID = "baostock-ingestion-test"


def normalized_slice(data_version: str = VERSION) -> BaoStockDataSlice:
    adapter = ContractCsvAdapter()
    frames = {
        table_name: adapter.read(
            table_name=table_name,
            source=FIXTURE_DIR / f"{table_name}.csv",
        )
        for table_name in ("instruments", "trading_calendar", "bars_daily", "daily_status")
    }
    for frame in frames.values():
        frame.loc[:, "data_version"] = data_version
        if "source" in frame:
            frame.loc[:, "source"] = "baostock"
    factors = pd.DataFrame(
        [
            {
                "listing_id": "SSE:600000:19991110",
                "effective_date": date(1999, 11, 10),
                "adj_factor": 1.0,
                "market_available_at": datetime(1999, 11, 10, 8, tzinfo=UTC),
                "system_available_at": NOW,
                "source": "baostock",
                "data_version": data_version,
            },
            {
                "listing_id": "SZSE:000001:19910403",
                "effective_date": date(1991, 4, 3),
                "adj_factor": 1.0,
                "market_available_at": datetime(1991, 4, 3, 8, tzinfo=UTC),
                "system_available_at": NOW,
                "source": "baostock",
                "data_version": data_version,
            },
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


class StubSource:
    def __init__(
        self,
        *,
        sink: ProviderEvidenceSink,
        load_calls: list[int],
        fail: bool,
    ) -> None:
        self.sink = sink
        self.load_calls = load_calls
        self.fail = fail

    def load_slice(
        self,
        *,
        codes: tuple[str, ...],
        start_date: date,
        end_date: date,
        data_version: str,
        system_available_at: datetime,
    ) -> BaoStockDataSlice:
        self.load_calls.append(1)
        status = EvidenceStatus.PROVIDER_ERROR if self.fail else EvidenceStatus.SUCCESS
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
                status=status,
                provider_error_code="1001" if self.fail else None,
                provider_error_message="simulated outage" if self.fail else None,
                fields=("date", "code"),
                rows=() if self.fail else ((start_date.isoformat(), codes[0]),),
            )
        )
        if self.fail:
            raise IngestionRunError("PROVIDER_ERROR", "simulated outage")
        return normalized_slice(data_version)


class SequencedSourceFactory:
    def __init__(self, *, failures: int = 0) -> None:
        self.failures = failures
        self.created = 0
        self.load_calls: list[int] = []

    def __call__(self, sink: ProviderEvidenceSink) -> StubSource:
        self.created += 1
        return StubSource(
            sink=sink,
            load_calls=self.load_calls,
            fail=self.created <= self.failures,
        )


def request(**overrides: object) -> BaoStockIngestionRequest:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "data_version": VERSION,
        "codes": ("sh.600000", "sz.000001"),
        "start_date": date(2024, 1, 2),
        "end_date": date(2024, 1, 2),
        "code_commit": "c" * 40,
    }
    values.update(overrides)
    return BaoStockIngestionRequest.model_validate(values)


def state(data_root: Path) -> IngestionRunSnapshot:
    path = data_root / "ingestion_runs" / RUN_ID / "state.json"
    return IngestionRunSnapshot.model_validate_json(path.read_text(encoding="utf-8"))


def test_successful_run_keeps_raw_evidence_checkpoint_and_published_version(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    factory = SequencedSourceFactory()

    result = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=lambda: NOW,
    ).run(request())

    assert result.attempt == 1
    assert not result.idempotent_reuse
    assert result.manifest.row_counts["bars_daily"] == 4
    assert result.manifest.source_evidence_manifest is not None
    assert len(result.parquet_files) == 5
    assert state(data_root).state is IngestionState.PUBLISHED
    assert (data_root / "raw" / "baostock" / RUN_ID / "attempt=0001" / "manifest.json").is_file()
    assert (
        data_root / "ingestion_runs" / RUN_ID / "attempt=0001" / "checkpoint" / "manifest.json"
    ).is_file()
    assert len(factory.load_calls) == 1


def test_second_identical_run_reuses_manifest_without_network(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    factory = SequencedSourceFactory()
    runner = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=lambda: NOW,
    )
    first = runner.run(request())

    second = runner.run(request())

    assert first.manifest.content_hash() == second.manifest.content_hash()
    assert second.idempotent_reuse
    assert second.attempt == 1
    assert len(factory.load_calls) == 1


def test_provider_failure_is_a_failed_attempt_and_retry_uses_new_attempt(
    tmp_path: Path,
) -> None:
    data_root = tmp_path / "data"
    factory = SequencedSourceFactory(failures=1)
    runner = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=lambda: NOW,
    )

    with pytest.raises(IngestionRunError, match="PROVIDER_ERROR"):
        runner.run(request())
    assert state(data_root).state is IngestionState.FAILED
    failed_raw = data_root / "raw" / "baostock" / RUN_ID / "attempt=0001" / "manifest.json"
    assert '"status":"FAILED"' in failed_raw.read_text(encoding="utf-8")

    result = runner.run(request())

    assert result.attempt == 2
    assert state(data_root).state is IngestionState.PUBLISHED
    assert len(factory.load_calls) == 2


def test_publish_interruption_reuses_checkpoint_without_refetching(tmp_path: Path) -> None:
    class InterruptingPublisher(FrameBatchPublisher):
        moved = 0

        def _after_dataset_moved(self, table_name: str) -> None:
            del table_name
            self.moved += 1
            if self.moved == 1:
                raise RuntimeError("simulated publication interruption")

    data_root = tmp_path / "data"
    factory = SequencedSourceFactory()
    interrupted = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        publisher=InterruptingPublisher(data_root=data_root),
        clock=lambda: NOW,
    )
    with pytest.raises(RuntimeError, match="publication interruption"):
        interrupted.run(request())
    assert state(data_root).state is IngestionState.FAILED
    assert len(factory.load_calls) == 1

    resumed = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=lambda: NOW,
    ).run(request())

    assert resumed.attempt == 1
    assert not resumed.idempotent_reuse
    assert len(factory.load_calls) == 1
    assert state(data_root).state is IngestionState.PUBLISHED


def test_same_run_id_cannot_change_request_identity(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    runner = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=SequencedSourceFactory(failures=1),
        clock=lambda: NOW,
    )
    with pytest.raises(IngestionRunError):
        runner.run(request())

    with pytest.raises(IngestionRunError, match="RUN_REQUEST_CONFLICT"):
        runner.run(request(codes=("sh.600000",)))


def test_existing_data_version_with_different_request_is_rejected(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    first_factory = SequencedSourceFactory()
    BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=first_factory,
        clock=lambda: NOW,
    ).run(request())

    conflicting = request(
        run_id="another-ingestion-run",
        codes=("sh.600000",),
    )
    with pytest.raises(IngestionRunError, match="PUBLISHED_VERSION_CONFLICT"):
        BaoStockIngestionRunner(
            data_root=data_root,
            source_factory=SequencedSourceFactory(),
            clock=lambda: NOW,
        ).run(conflicting)


def test_tampered_checkpoint_is_rejected_instead_of_refetched(tmp_path: Path) -> None:
    class AlwaysFailPublisher(FrameBatchPublisher):
        def publish(self, request):  # type: ignore[no-untyped-def]
            raise RuntimeError("stop after checkpoint")

    data_root = tmp_path / "data"
    factory = SequencedSourceFactory()
    runner = BaoStockIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        publisher=AlwaysFailPublisher(data_root=data_root),
        clock=lambda: NOW,
    )
    with pytest.raises(RuntimeError, match="stop after checkpoint"):
        runner.run(request())
    checkpoint_file = (
        data_root / "ingestion_runs" / RUN_ID / "attempt=0001" / "checkpoint" / "bars_daily.parquet"
    )
    checkpoint_file.write_bytes(checkpoint_file.read_bytes() + b"tamper")

    with pytest.raises(IngestionRunError, match="CHECKPOINT_TAMPERED"):
        BaoStockIngestionRunner(
            data_root=data_root,
            source_factory=factory,
            clock=lambda: NOW,
        ).run(request())

    assert len(factory.load_calls) == 1
    assert state(data_root).state is IngestionState.FAILED
    assert state(data_root).error_code == "CHECKPOINT_TAMPERED"
