import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

from ashare_quant.data.evidence import (
    EvidenceAttemptStatus,
    EvidenceStatus,
    JsonlEvidenceRecorder,
    ProviderRequestEvidence,
)

STARTED = datetime(2024, 1, 2, 8, 0, tzinfo=UTC)
FINISHED = datetime(2024, 1, 2, 8, 1, tzinfo=UTC)


def evidence(**overrides: object) -> ProviderRequestEvidence:
    values: dict[str, object] = {
        "endpoint": "query_history_k_data_plus",
        "request_args": ("sh.600000",),
        "request_kwargs": {"start_date": "2024-01-02", "adjustflag": "3"},
        "started_at": STARTED,
        "finished_at": FINISHED,
        "status": EvidenceStatus.SUCCESS,
        "fields": ("date", "code", "close"),
        "rows": (("2024-01-02", "sh.600000", "10.20"),),
    }
    values.update(overrides)
    return ProviderRequestEvidence(**values)  # type: ignore[arg-type]


def test_jsonl_recorder_persists_raw_strings_and_hash_linked_manifest(tmp_path: Path) -> None:
    data_root = tmp_path / "data"
    recorder = JsonlEvidenceRecorder(
        data_root=data_root,
        source="baostock",
        run_id="run-20240102",
        attempt=1,
        started_at=STARTED,
    )

    recorder.record(evidence())
    publication = recorder.finalize(
        status=EvidenceAttemptStatus.SUCCEEDED,
        finished_at=FINISHED,
    )

    lines = publication.manifest.request_records
    records_path = data_root / lines.relative_path
    payload = json.loads(records_path.read_text(encoding="utf-8"))
    assert payload["request_args"] == ["sh.600000"]
    assert payload["rows"] == [["2024-01-02", "sh.600000", "10.20"]]
    assert publication.manifest.request_count == 1
    assert publication.manifest.provider_row_count == 1
    assert publication.manifest.endpoint_counts == {"query_history_k_data_plus": 1}
    assert lines.sha256 == hashlib.sha256(records_path.read_bytes()).hexdigest()
    assert publication.manifest_file.relative_path.endswith("attempt=0001/manifest.json")


def test_failed_attempt_keeps_provider_error_evidence(tmp_path: Path) -> None:
    recorder = JsonlEvidenceRecorder(
        data_root=tmp_path / "data",
        source="baostock",
        run_id="run-20240102",
        attempt=2,
        started_at=STARTED,
    )
    recorder.record(
        evidence(
            status=EvidenceStatus.PROVIDER_ERROR,
            provider_error_code="1001",
            provider_error_message="unavailable",
            fields=(),
            rows=(),
        )
    )

    publication = recorder.finalize(
        status=EvidenceAttemptStatus.FAILED,
        finished_at=FINISHED,
        error_code="PROVIDER_ERROR",
        error_message="query failed",
    )

    assert publication.manifest.status is EvidenceAttemptStatus.FAILED
    assert publication.manifest.error_code == "PROVIDER_ERROR"
    assert publication.manifest.request_count == 1
    assert publication.manifest.provider_row_count == 0


def test_recorder_rejects_duplicate_attempt_and_post_finalize_writes(tmp_path: Path) -> None:
    kwargs = {
        "data_root": tmp_path / "data",
        "source": "baostock",
        "run_id": "run-20240102",
        "attempt": 1,
        "started_at": STARTED,
    }
    recorder = JsonlEvidenceRecorder(**kwargs)
    recorder.finalize(status=EvidenceAttemptStatus.SUCCEEDED, finished_at=FINISHED)

    with pytest.raises(RuntimeError, match="after finalization"):
        recorder.record(evidence())
    with pytest.raises(RuntimeError, match="already finalized"):
        recorder.finalize(status=EvidenceAttemptStatus.SUCCEEDED, finished_at=FINISHED)
    with pytest.raises(FileExistsError):
        JsonlEvidenceRecorder(**kwargs)


def test_recorder_validates_safe_paths_attempts_and_utc_times(tmp_path: Path) -> None:
    base = {
        "data_root": tmp_path / "data",
        "source": "baostock",
        "run_id": "run-20240102",
        "attempt": 1,
        "started_at": STARTED,
    }
    with pytest.raises(ValueError, match="run_id"):
        JsonlEvidenceRecorder(**(base | {"run_id": "../escape"}))
    with pytest.raises(ValueError, match="attempt"):
        JsonlEvidenceRecorder(**(base | {"attempt": 0}))
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        JsonlEvidenceRecorder(**(base | {"started_at": datetime(2024, 1, 2, 8)}))
    with pytest.raises(ValueError, match="must use UTC"):
        JsonlEvidenceRecorder(
            **(base | {"started_at": datetime(2024, 1, 2, 16, tzinfo=timezone(timedelta(hours=8)))})
        )


def test_manifest_parser_rejects_unknown_fields(tmp_path: Path) -> None:
    recorder = JsonlEvidenceRecorder(
        data_root=tmp_path / "data",
        source="baostock",
        run_id="run-20240102",
        attempt=1,
        started_at=STARTED,
    )
    publication = recorder.finalize(
        status=EvidenceAttemptStatus.SUCCEEDED,
        finished_at=FINISHED,
    )
    payload = publication.manifest.model_dump(mode="json") | {"unexpected": True}

    with pytest.raises(ValidationError):
        publication.manifest.model_validate(payload)
