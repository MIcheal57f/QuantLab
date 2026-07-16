"""Durable raw provider evidence written before normalized data publication."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, field_validator

from ashare_quant.data.manifest import FileManifest, build_file_manifest

_RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")


class EvidenceStatus(StrEnum):
    """Outcome of one provider request."""

    SUCCESS = "SUCCESS"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    EXCEPTION = "EXCEPTION"


class EvidenceAttemptStatus(StrEnum):
    """Final outcome of one complete acquisition attempt."""

    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class ProviderRequestEvidence:
    """Raw request and response values before provider-specific normalization."""

    endpoint: str
    request_args: tuple[object, ...]
    request_kwargs: dict[str, object]
    started_at: datetime
    finished_at: datetime
    status: EvidenceStatus
    provider_error_code: str | None = None
    provider_error_message: str | None = None
    fields: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()


class ProviderEvidenceSink(Protocol):
    """Replaceable sink used by data adapters without knowing storage details."""

    def record(self, evidence: ProviderRequestEvidence) -> None: ...


class NullEvidenceSink:
    """Default no-op sink for unit tests and non-publishing exploration."""

    def record(self, evidence: ProviderRequestEvidence) -> None:
        del evidence


class RawEvidenceManifest(BaseModel):
    """Hash-linked description of one raw acquisition attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_schema_version: str = "1"
    run_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")
    attempt: int = Field(ge=1)
    source: str = Field(min_length=1)
    started_at: datetime
    finished_at: datetime
    status: EvidenceAttemptStatus
    request_records: FileManifest
    request_count: NonNegativeInt
    provider_row_count: NonNegativeInt
    endpoint_counts: dict[str, NonNegativeInt]
    error_code: str | None = None
    error_message: str | None = None

    @field_validator("started_at", "finished_at")
    @classmethod
    def validate_utc_time(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Evidence timestamps must be timezone-aware UTC.")
        if value.utcoffset() != timedelta(0):
            raise ValueError("Evidence timestamps must use UTC.")
        return value

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json", exclude_none=True)
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class RawEvidencePublication:
    """Manifest model and file identity returned after finalization."""

    manifest: RawEvidenceManifest
    manifest_path: Path
    manifest_file: FileManifest


class JsonlEvidenceRecorder:
    """Append and fsync one JSON record per provider request."""

    def __init__(
        self,
        *,
        data_root: Path,
        source: str,
        run_id: str,
        attempt: int,
        started_at: datetime,
    ) -> None:
        if not _RUN_ID_PATTERN.fullmatch(run_id):
            raise ValueError("run_id contains unsafe or unsupported characters.")
        if attempt < 1:
            raise ValueError("attempt must be at least one.")
        _require_utc(started_at)
        self.data_root = data_root.resolve()
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.source = source
        self.run_id = run_id
        self.attempt = attempt
        self.started_at = started_at
        self.attempt_root = self.data_root / "raw" / source / run_id / f"attempt={attempt:04d}"
        self.attempt_root.mkdir(parents=True, exist_ok=False)
        self.records_path = self.attempt_root / "requests.jsonl"
        self.records_path.touch(exist_ok=False)
        self.manifest_path = self.attempt_root / "manifest.json"
        self._request_count = 0
        self._provider_row_count = 0
        self._endpoint_counts: dict[str, int] = {}
        self._finalized = False

    def record(self, evidence: ProviderRequestEvidence) -> None:
        """Persist one response before the adapter starts normalizing it."""

        if self._finalized:
            raise RuntimeError("Cannot record evidence after finalization.")
        _require_utc(evidence.started_at)
        _require_utc(evidence.finished_at)
        self._request_count += 1
        self._provider_row_count += len(evidence.rows)
        self._endpoint_counts[evidence.endpoint] = (
            self._endpoint_counts.get(evidence.endpoint, 0) + 1
        )
        payload = {
            "endpoint": evidence.endpoint,
            "fields": list(evidence.fields),
            "finished_at": evidence.finished_at.isoformat(),
            "provider_error_code": evidence.provider_error_code,
            "provider_error_message": evidence.provider_error_message,
            "request_args": _json_safe(evidence.request_args),
            "request_kwargs": _json_safe(evidence.request_kwargs),
            "rows": [list(row) for row in evidence.rows],
            "sequence": self._request_count,
            "started_at": evidence.started_at.isoformat(),
            "status": evidence.status.value,
        }
        encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
        with self.records_path.open("a", encoding="utf-8", newline="\n") as file_handle:
            file_handle.write(encoded)
            file_handle.write("\n")
            file_handle.flush()
            os.fsync(file_handle.fileno())

    def finalize(
        self,
        *,
        status: EvidenceAttemptStatus,
        finished_at: datetime,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> RawEvidencePublication:
        """Seal the attempt with hashes; it cannot accept further records."""

        if self._finalized:
            raise RuntimeError("Evidence attempt is already finalized.")
        _require_utc(finished_at)
        records_manifest = build_file_manifest(
            root=self.data_root,
            file_path=self.records_path,
            row_count=self._request_count,
            schema_version="1",
        )
        manifest = RawEvidenceManifest(
            run_id=self.run_id,
            attempt=self.attempt,
            source=self.source,
            started_at=self.started_at,
            finished_at=finished_at,
            status=status,
            request_records=records_manifest,
            request_count=self._request_count,
            provider_row_count=self._provider_row_count,
            endpoint_counts=dict(sorted(self._endpoint_counts.items())),
            error_code=error_code,
            error_message=error_message,
        )
        with self.manifest_path.open("x", encoding="utf-8", newline="\n") as file_handle:
            file_handle.write(manifest.canonical_json())
            file_handle.write("\n")
            file_handle.flush()
            os.fsync(file_handle.fileno())
        manifest_file = build_file_manifest(
            root=self.data_root,
            file_path=self.manifest_path,
            row_count=self._request_count,
            schema_version=manifest.evidence_schema_version,
        )
        self._finalized = True
        return RawEvidencePublication(
            manifest=manifest,
            manifest_path=self.manifest_path,
            manifest_file=manifest_file,
        )

    @classmethod
    def read(cls, source: Path) -> RawEvidenceManifest:
        return RawEvidenceManifest.model_validate_json(source.read_text(encoding="utf-8"))


def _require_utc(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware UTC.")
    if value.utcoffset() != timedelta(0):
        raise ValueError("Timestamp must use UTC.")


def _json_safe(value: object) -> object:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, tuple | list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return repr(value)
