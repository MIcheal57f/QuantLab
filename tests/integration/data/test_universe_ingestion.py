from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from ashare_quant.data.baostock_universe import BaoStockUniverseRevision
from ashare_quant.data.evidence import (
    EvidenceStatus,
    ProviderEvidenceSink,
    ProviderRequestEvidence,
)
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe_ingestion import (
    BaoStockUniverseIngestionRequest,
    BaoStockUniverseIngestionRunner,
    UniverseCheckpointManifest,
    UniverseIngestionError,
    _parse_legacy_records,
)

NOW = datetime(2024, 7, 1, tzinfo=UTC)
START = date(2024, 5, 20)
END = date(2024, 6, 21)
VERSION = "v20240621-recoverable-csi800"
RUN_ID = "recoverable-csi800-fixture"
BASE_300 = tuple(f"sh.{ticker:06d}" for ticker in range(600000, 600300))
ADDED_300 = tuple(f"sh.{ticker:06d}" for ticker in range(601000, 601012))
NEW_300 = BASE_300[12:] + ADDED_300
CSI500 = tuple(f"sz.{ticker:06d}" for ticker in range(100000, 100500))


def request(**overrides: object) -> BaoStockUniverseIngestionRequest:
    values: dict[str, object] = {
        "run_id": RUN_ID,
        "data_version": VERSION,
        "universe": "csi800",
        "start_date": START,
        "end_date": END,
        "code_commit": "c" * 40,
        "request_timeout_seconds": 30,
        "max_revision_retries": 1,
        "retry_backoff_seconds": 0,
    }
    values.update(overrides)
    return BaoStockUniverseIngestionRequest.model_validate(values)


class StubUniverseSource:
    def __init__(self, *, sink: ProviderEvidenceSink, owner: StubUniverseFactory) -> None:
        self.sink = sink
        self.owner = owner

    def load_revision(
        self,
        *,
        universe: str,
        query_date: date,
    ) -> BaoStockUniverseRevision:
        self.owner.revision_calls.append((universe, query_date))
        call_number = len(self.owner.revision_calls)
        endpoint = "query_hs300_stocks" if universe == "csi300" else "query_zz500_stocks"
        if self.owner.fail_on_call == call_number:
            self.sink.record(
                ProviderRequestEvidence(
                    endpoint=endpoint,
                    request_args=(),
                    request_kwargs={"date": query_date.isoformat()},
                    started_at=NOW,
                    finished_at=NOW,
                    status=EvidenceStatus.PROVIDER_ERROR,
                    provider_error_code="1001",
                    provider_error_message="simulated outage",
                )
            )
            self.owner.fail_on_call = None
            raise UniverseIngestionError("PROVIDER_ERROR", "simulated outage")

        effective_date = date(2024, 6, 17) if query_date == END else START
        members = (
            NEW_300
            if universe == "csi300" and effective_date > START
            else (BASE_300 if universe == "csi300" else CSI500)
        )
        self.sink.record(
            ProviderRequestEvidence(
                endpoint=endpoint,
                request_args=(),
                request_kwargs={"date": query_date.isoformat()},
                started_at=NOW,
                finished_at=NOW,
                status=EvidenceStatus.SUCCESS,
                fields=("updateDate", "code", "code_name"),
                rows=tuple((effective_date.isoformat(), code, code) for code in members),
            )
        )
        return BaoStockUniverseRevision(
            universe=universe,
            query_date=query_date,
            effective_date=effective_date,
            members=tuple(sorted(members)),
        )

    def load_master_instruments(
        self,
        *,
        member_codes: frozenset[str],
        data_version: str,
        system_available_at: datetime,
    ) -> pd.DataFrame:
        self.owner.master_calls += 1
        self.sink.record(
            ProviderRequestEvidence(
                endpoint="query_stock_basic",
                request_args=(),
                request_kwargs={},
                started_at=NOW,
                finished_at=NOW,
                status=EvidenceStatus.SUCCESS,
                fields=("code",),
                rows=tuple((code,) for code in sorted(member_codes)),
            )
        )
        rows = []
        for code in sorted(member_codes):
            prefix, ticker = code.split(".")
            exchange = "SSE" if prefix == "sh" else "SZSE"
            rows.append(
                {
                    "listing_id": f"{exchange}:{ticker}:20000101",
                    "symbol": f"{ticker}.{'SH' if prefix == 'sh' else 'SZ'}",
                    "ticker": ticker,
                    "exchange": exchange,
                    "asset_type": "COMMON_STOCK",
                    "name": code,
                    "list_date": date(2000, 1, 1),
                    "delist_date": None,
                    "board": None,
                    "lot_size": 100,
                    "price_tick": "0.01",
                    "currency": "CNY",
                    "source": "baostock",
                    "source_symbol": code,
                    "market_available_at": system_available_at,
                    "system_available_at": system_available_at,
                    "data_version": data_version,
                }
            )
        return pd.DataFrame(rows, columns=get_schema("instruments").column_names)


class StubUniverseFactory:
    def __init__(self, *, fail_on_call: int | None = None) -> None:
        self.fail_on_call = fail_on_call
        self.revision_calls: list[tuple[str, date]] = []
        self.master_calls = 0

    def __call__(self, sink: ProviderEvidenceSink) -> StubUniverseSource:
        return StubUniverseSource(sink=sink, owner=self)


def test_revision_failure_resumes_from_atomic_checkpoint(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    factory = StubUniverseFactory(fail_on_call=3)
    runner = BaoStockUniverseIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=lambda: NOW,
    )

    with pytest.raises(UniverseIngestionError, match="PROVIDER_ERROR"):
        runner.run(request())

    checkpoint_path = data_root / "universe_ingestion_runs" / RUN_ID / "checkpoint.json"
    checkpoint = UniverseCheckpointManifest.model_validate_json(
        checkpoint_path.read_text(encoding="utf-8")
    )
    assert len(checkpoint.revisions) == 2
    assert [item.component for item in checkpoint.revisions] == ["csi300", "csi300"]
    state = json.loads((checkpoint_path.parent / "state.json").read_text(encoding="utf-8"))
    assert state["component_revision_counts"] == {"csi300": 2, "csi500": 0}

    resumed_request = request(code_commit="d" * 40)
    result = runner.run(resumed_request)

    assert result.provider_snapshot_count == 4
    assert result.distinct_composition_count == 2
    assert result.manifest.row_counts["instruments"] == 812
    assert result.manifest.row_counts["universe_memberships"] == 812
    assert result.manifest.code_commit == "d" * 40
    resume_history = data_root / "universe_ingestion_runs" / RUN_ID / "resume_requests.jsonl"
    assert "d" * 40 in resume_history.read_text(encoding="utf-8")
    assert factory.revision_calls.count(("csi300", END)) == 1
    assert factory.revision_calls.count(("csi300", date(2024, 6, 16))) == 1
    assert factory.master_calls == 1

    reused = runner.run(resumed_request)
    assert reused.idempotent_reuse
    assert factory.master_calls == 1


def test_legacy_raw_requests_are_imported_and_hash_bound(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    path = data_root / "raw" / "baostock" / RUN_ID / "attempt=0003" / "requests.jsonl"
    path.parent.mkdir(parents=True)
    payloads = [
        legacy_payload(
            endpoint="query_hs300_stocks",
            query_date=END,
            effective_date=date(2024, 6, 17),
            members=NEW_300,
            sequence=1,
        ),
        legacy_payload(
            endpoint="query_hs300_stocks",
            query_date=date(2024, 6, 16),
            effective_date=START,
            members=BASE_300,
            sequence=2,
        ),
    ]
    path.write_text(
        "".join(
            json.dumps(item, separators=(",", ":"), sort_keys=True) + "\n" for item in payloads
        ),
        encoding="utf-8",
        newline="\n",
    )

    revisions = _parse_legacy_records(
        data_root=data_root,
        records_path=path,
        request=request(),
    )

    assert len(revisions) == 2
    assert {item.effective_date for item in revisions} == {START, date(2024, 6, 17)}
    assert all(item.evidence_file.relative_path.endswith("requests.jsonl") for item in revisions)


def test_changed_checkpoint_evidence_is_rejected(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    factory = StubUniverseFactory(fail_on_call=3)
    runner = BaoStockUniverseIngestionRunner(
        data_root=data_root,
        source_factory=factory,
        clock=lambda: NOW,
    )
    with pytest.raises(UniverseIngestionError):
        runner.run(request())
    checkpoint_path = data_root / "universe_ingestion_runs" / RUN_ID / "checkpoint.json"
    checkpoint = UniverseCheckpointManifest.model_validate_json(
        checkpoint_path.read_text(encoding="utf-8")
    )
    evidence_path = data_root / checkpoint.revisions[0].evidence_file.relative_path
    evidence_path.write_bytes(evidence_path.read_bytes() + b"tamper")

    with pytest.raises(UniverseIngestionError, match="CHECKPOINT_FILE_CHANGED"):
        runner.run(request())


def legacy_payload(
    *,
    endpoint: str,
    query_date: date,
    effective_date: date,
    members: tuple[str, ...],
    sequence: int,
) -> dict[str, object]:
    return {
        "endpoint": endpoint,
        "fields": ["updateDate", "code", "code_name"],
        "finished_at": NOW.isoformat(),
        "provider_error_code": None,
        "provider_error_message": None,
        "request_args": [],
        "request_kwargs": {"date": query_date.isoformat()},
        "rows": [[effective_date.isoformat(), code, code] for code in members],
        "sequence": sequence,
        "started_at": NOW.isoformat(),
        "status": "SUCCESS",
    }
