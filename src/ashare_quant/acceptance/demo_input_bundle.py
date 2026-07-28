"""Deterministic, hash-verified delivery bundles for the M5A demo input."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO, Self
from zipfile import ZIP_STORED, BadZipFile, ZipFile, ZipInfo

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, field_validator, model_validator

from ashare_quant.data.evidence import JsonlEvidenceRecorder
from ashare_quant.data.manifest import DataVersionManifest, FileManifest
from ashare_quant.data.research_sample import (
    BoundResearchSample,
    load_bound_research_sample,
)

_SAFE_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$"
_SHA256 = r"^[0-9a-f]{64}$"
_MANIFEST_NAME = "bundle_manifest.json"
_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_ROOT_NAMES = frozenset({"sample", "market", "universe"})
_MAX_BUNDLE_FILES = 256
_MAX_BUNDLE_PAYLOAD_BYTES = 64 * 1024 * 1024
_MAX_MANIFEST_BYTES = 1024 * 1024


class DemoInputBundleError(RuntimeError):
    """Stable failure raised when a portable input bundle cannot be trusted."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class DemoInputBundleFile(BaseModel):
    """One immutable payload file inside a demo input bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    relative_path: str
    size_bytes: NonNegativeInt = Field(le=_MAX_BUNDLE_PAYLOAD_BYTES)
    sha256: str = Field(pattern=_SHA256)

    @field_validator("relative_path")
    @classmethod
    def validate_relative_path(cls, value: str) -> str:
        _validate_bundle_path(value)
        if value.split("/", maxsplit=1)[0] not in _ROOT_NAMES:
            raise ValueError(f"Bundle payload must start with one of {sorted(_ROOT_NAMES)}.")
        return value


class DemoInputBundleManifest(BaseModel):
    """Portable identity of the sample and both verified parent data versions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle_schema_version: str = "1"
    bundle_id: str = Field(pattern=_SAFE_ID)
    sample_id: str = Field(pattern=_SAFE_ID)
    sample_manifest_sha256: str = Field(pattern=_SHA256)
    market_data_version: str = Field(pattern=_SAFE_ID)
    market_manifest_sha256: str = Field(pattern=_SHA256)
    universe_data_version: str = Field(pattern=_SAFE_ID)
    universe_manifest_sha256: str = Field(pattern=_SHA256)
    source: str = Field(min_length=1, max_length=128)
    files: tuple[DemoInputBundleFile, ...] = Field(
        min_length=1,
        max_length=_MAX_BUNDLE_FILES,
    )

    @model_validator(mode="after")
    def validate_files(self) -> Self:
        paths = tuple(file.relative_path for file in self.files)
        if paths != tuple(sorted(paths)):
            raise ValueError("Bundle files must use deterministic path ordering.")
        if len(paths) != len(set(paths)):
            raise ValueError("Bundle files cannot contain duplicate paths.")
        if self.payload_bytes > _MAX_BUNDLE_PAYLOAD_BYTES:
            raise ValueError("Bundle payload exceeds the fixed delivery size limit.")
        return self

    def canonical_json(self) -> str:
        payload = self.model_dump(mode="json")
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)

    def content_hash(self) -> str:
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    @property
    def payload_bytes(self) -> int:
        return sum(file.size_bytes for file in self.files)


@dataclass(frozen=True, slots=True)
class DemoInputBundleResult:
    manifest: DemoInputBundleManifest
    bundle_path: Path
    bundle_sha256: str
    idempotent_reuse: bool


@dataclass(frozen=True, slots=True)
class InstalledDemoInput:
    manifest: DemoInputBundleManifest
    input_root: Path
    sample_root: Path
    market_data_root: Path
    universe_data_root: Path
    bundle_sha256: str
    idempotent_reuse: bool


def export_demo_input_bundle(
    *,
    bundle_id: str,
    sample_root: Path,
    sample_id: str,
    market_data_root: Path,
    universe_data_root: Path,
    destination: Path,
) -> DemoInputBundleResult:
    """Export only the files reachable from one verified research sample."""

    bound = load_bound_research_sample(
        sample_root=sample_root,
        sample_id=sample_id,
        universe_data_root=universe_data_root,
        market_data_root=market_data_root,
    )
    sources = _bundle_sources(
        bound=bound,
        sample_root=sample_root.resolve(),
        market_root=market_data_root.resolve(),
        universe_root=universe_data_root.resolve(),
    )
    files = tuple(
        DemoInputBundleFile(
            relative_path=relative_path,
            size_bytes=source.stat().st_size,
            sha256=_sha256_file(source),
        )
        for relative_path, source in sorted(sources.items())
    )
    sample_manifest_path = bound.manifest_path.resolve()
    market_manifest_path = (
        market_data_root.resolve()
        / "manifests"
        / f"{bound.manifest.request.market_data_version}.json"
    )
    universe_manifest_path = (
        universe_data_root.resolve()
        / "manifests"
        / f"{bound.manifest.request.universe_data_version}.json"
    )
    if bound.manifest.market_version.source != bound.manifest.universe_version.source:
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_MISMATCH",
            "Market and Universe parents must use the same source for the fixed demo.",
        )
    manifest = DemoInputBundleManifest(
        bundle_id=bundle_id,
        sample_id=sample_id,
        sample_manifest_sha256=_sha256_file(sample_manifest_path),
        market_data_version=bound.manifest.request.market_data_version,
        market_manifest_sha256=_sha256_file(market_manifest_path),
        universe_data_version=bound.manifest.request.universe_data_version,
        universe_manifest_sha256=_sha256_file(universe_manifest_path),
        source=bound.manifest.market_version.source,
        files=files,
    )

    resolved_destination = destination.resolve()
    resolved_destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="demo-input-bundle-", dir=resolved_destination.parent) as temp:
        staged = Path(temp) / resolved_destination.name
        _write_bundle(staged, manifest=manifest, sources=sources)
        restored = read_demo_input_bundle_manifest(staged)
        if restored != manifest:
            raise DemoInputBundleError(
                "DEMO_INPUT_BUNDLE_ROUND_TRIP_FAILED",
                "Bundle manifest changed during ZIP round trip.",
            )
        bundle_sha256 = _sha256_file(staged)
        if resolved_destination.exists():
            if not resolved_destination.is_file():
                raise DemoInputBundleError(
                    "DEMO_INPUT_BUNDLE_PATH_CONFLICT",
                    f"Bundle destination is not a file: {resolved_destination}",
                )
            existing = read_demo_input_bundle_manifest(resolved_destination)
            if existing != manifest or _sha256_file(resolved_destination) != bundle_sha256:
                raise DemoInputBundleError(
                    "DEMO_INPUT_BUNDLE_PATH_CONFLICT",
                    "Bundle destination already contains different bytes or identity.",
                )
            return DemoInputBundleResult(
                manifest=manifest,
                bundle_path=resolved_destination,
                bundle_sha256=bundle_sha256,
                idempotent_reuse=True,
            )
        staged.replace(resolved_destination)
    return DemoInputBundleResult(
        manifest=manifest,
        bundle_path=resolved_destination,
        bundle_sha256=bundle_sha256,
        idempotent_reuse=False,
    )


def install_demo_input_bundle(*, bundle_path: Path, input_root: Path) -> InstalledDemoInput:
    """Verify and atomically install a bundle into three isolated input roots."""

    try:
        resolved_bundle = bundle_path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise DemoInputBundleError(
            "DEMO_INPUT_BUNDLE_NOT_FOUND",
            f"Input bundle does not exist: {bundle_path}",
        ) from exc
    manifest = read_demo_input_bundle_manifest(resolved_bundle)
    bundle_sha256 = _sha256_file(resolved_bundle)
    resolved_root = input_root.resolve()
    if resolved_root.exists():
        _verify_installed_files(resolved_root, manifest)
        _verify_installed_sample(resolved_root, manifest)
        return _installed_result(
            manifest=manifest,
            input_root=resolved_root,
            bundle_sha256=bundle_sha256,
            reused=True,
        )

    resolved_root.parent.mkdir(parents=True, exist_ok=True)
    staging_root = resolved_root.parent / ".staging"
    staging_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="demo-input-install-", dir=staging_root) as temp:
        staged = Path(temp) / resolved_root.name
        staged.mkdir()
        try:
            with ZipFile(resolved_bundle, "r") as archive:
                for entry in manifest.files:
                    source = archive.open(entry.relative_path, "r")
                    target = staged / Path(entry.relative_path)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source, target.open("xb") as destination:
                        _copy_stream(source, destination)
        except (BadZipFile, KeyError) as exc:
            raise DemoInputBundleError(
                "INVALID_DEMO_INPUT_BUNDLE",
                "Bundle payload could not be extracted.",
            ) from exc
        (staged / _MANIFEST_NAME).write_text(
            manifest.canonical_json() + "\n",
            encoding="utf-8",
            newline="\n",
        )
        _verify_installed_files(staged, manifest)
        _verify_installed_sample(staged, manifest)
        staged.replace(resolved_root)
    return _installed_result(
        manifest=manifest,
        input_root=resolved_root,
        bundle_sha256=bundle_sha256,
        reused=False,
    )


def read_demo_input_bundle_manifest(bundle_path: Path) -> DemoInputBundleManifest:
    """Read a bundle manifest only after validating every archive member."""

    try:
        resolved = bundle_path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise DemoInputBundleError(
            "DEMO_INPUT_BUNDLE_NOT_FOUND",
            f"Input bundle does not exist: {bundle_path}",
        ) from exc
    try:
        with ZipFile(resolved, "r") as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_BUNDLE_FILES + 1:
                raise DemoInputBundleError(
                    "DEMO_INPUT_BUNDLE_LIMIT_EXCEEDED",
                    "Bundle contains too many ZIP members.",
                )
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise DemoInputBundleError(
                    "DUPLICATE_DEMO_INPUT_MEMBER",
                    "Bundle contains duplicate ZIP member names.",
                )
            if _MANIFEST_NAME not in names:
                raise DemoInputBundleError(
                    "DEMO_INPUT_MANIFEST_NOT_FOUND",
                    f"Bundle does not contain {_MANIFEST_NAME}.",
                )
            manifest_info = archive.getinfo(_MANIFEST_NAME)
            _validate_zip_info(manifest_info)
            if manifest_info.file_size > _MAX_MANIFEST_BYTES:
                raise DemoInputBundleError(
                    "DEMO_INPUT_BUNDLE_LIMIT_EXCEEDED",
                    "Bundle manifest exceeds the fixed delivery size limit.",
                )
            try:
                manifest = DemoInputBundleManifest.model_validate_json(
                    archive.read(manifest_info).decode("utf-8")
                )
            except (UnicodeDecodeError, ValueError) as exc:
                raise DemoInputBundleError(
                    "INVALID_DEMO_INPUT_MANIFEST",
                    "Bundle manifest is not valid strict UTF-8 JSON.",
                ) from exc
            expected_names = {_MANIFEST_NAME, *(file.relative_path for file in manifest.files)}
            if set(names) != expected_names:
                missing = sorted(expected_names - set(names))
                extra = sorted(set(names) - expected_names)
                raise DemoInputBundleError(
                    "DEMO_INPUT_MEMBER_SET_MISMATCH",
                    f"Bundle members differ from the manifest; missing={missing}, extra={extra}.",
                )
            for entry in manifest.files:
                info = archive.getinfo(entry.relative_path)
                _validate_zip_info(info)
                if info.file_size != entry.size_bytes:
                    raise DemoInputBundleError(
                        "DEMO_INPUT_FILE_SIZE_CHANGED",
                        f"Bundle member size changed: {entry.relative_path}",
                    )
                with archive.open(info, "r") as source:
                    observed = _sha256_stream(source)
                if observed != entry.sha256:
                    raise DemoInputBundleError(
                        "DEMO_INPUT_FILE_CHANGED",
                        f"Bundle member hash changed: {entry.relative_path}",
                    )
            return manifest
    except BadZipFile as exc:
        raise DemoInputBundleError(
            "INVALID_DEMO_INPUT_BUNDLE",
            f"Input is not a readable ZIP bundle: {resolved}",
        ) from exc


def _bundle_sources(
    *,
    bound: BoundResearchSample,
    sample_root: Path,
    market_root: Path,
    universe_root: Path,
) -> dict[str, Path]:
    sources: dict[str, Path] = {}
    _add_source(sources, prefix="sample", root=sample_root, path=bound.manifest_path)
    _add_file_entry(
        sources,
        prefix="sample",
        root=sample_root,
        entry=bound.manifest.selected_instruments_file,
    )
    _add_file_entry(
        sources,
        prefix="sample",
        root=sample_root,
        entry=bound.manifest.validation_report_file,
    )
    _add_data_version(
        sources,
        prefix="market",
        root=market_root,
        manifest=bound.market_version.manifest,
    )
    _add_data_version(
        sources,
        prefix="universe",
        root=universe_root,
        manifest=bound.universe_version.manifest,
    )
    return sources


def _add_data_version(
    sources: dict[str, Path],
    *,
    prefix: str,
    root: Path,
    manifest: DataVersionManifest,
) -> None:
    manifest_path = root / "manifests" / f"{manifest.data_version}.json"
    _add_source(sources, prefix=prefix, root=root, path=manifest_path)
    _add_source(
        sources,
        prefix=prefix,
        root=root,
        path=root / manifest.validation_report_path,
    )
    for dataset in manifest.datasets:
        for entry in dataset.files:
            _add_file_entry(sources, prefix=prefix, root=root, entry=entry)
    if manifest.source_evidence_manifest is not None:
        _add_file_entry(
            sources,
            prefix=prefix,
            root=root,
            entry=manifest.source_evidence_manifest,
        )
        evidence_path = root / manifest.source_evidence_manifest.relative_path
        evidence = JsonlEvidenceRecorder.read(evidence_path)
        _verify_file_entry(root, evidence.request_records)
        _add_file_entry(
            sources,
            prefix=prefix,
            root=root,
            entry=evidence.request_records,
        )


def _add_file_entry(
    sources: dict[str, Path],
    *,
    prefix: str,
    root: Path,
    entry: FileManifest,
) -> None:
    _verify_file_entry(root, entry)
    _add_source(sources, prefix=prefix, root=root, path=root / entry.relative_path)


def _add_source(
    sources: dict[str, Path],
    *,
    prefix: str,
    root: Path,
    path: Path,
) -> None:
    try:
        resolved_root = root.resolve(strict=True)
        resolved_path = path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_MISSING",
            f"Bundle source file or root is missing: {path}",
        ) from exc
    if not resolved_path.is_file():
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_NOT_FILE",
            f"Bundle source is not a file: {resolved_path}",
        )
    try:
        relative = resolved_path.relative_to(resolved_root).as_posix()
    except ValueError as exc:
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_OUTSIDE_ROOT",
            f"Bundle source is outside its declared root: {resolved_path}",
        ) from exc
    bundle_path = f"{prefix}/{relative}"
    _validate_bundle_path(bundle_path)
    existing = sources.get(bundle_path)
    if existing is not None and existing != resolved_path:
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_COLLISION",
            f"Two source files map to {bundle_path}.",
        )
    sources[bundle_path] = resolved_path


def _verify_file_entry(root: Path, entry: FileManifest) -> None:
    path = root / entry.relative_path
    if not path.is_file():
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_MISSING",
            f"Manifest-bound source file is missing: {path}",
        )
    if path.stat().st_size != entry.size_bytes or _sha256_file(path) != entry.sha256:
        raise DemoInputBundleError(
            "DEMO_INPUT_SOURCE_CHANGED",
            f"Manifest-bound source file changed: {path}",
        )


def _write_bundle(
    path: Path,
    *,
    manifest: DemoInputBundleManifest,
    sources: dict[str, Path],
) -> None:
    with ZipFile(path, "x", compression=ZIP_STORED) as archive:
        _write_zip_bytes(
            archive,
            _MANIFEST_NAME,
            (manifest.canonical_json() + "\n").encode("utf-8"),
        )
        for relative_path, source in sorted(sources.items()):
            _write_zip_bytes(archive, relative_path, source.read_bytes())


def _write_zip_bytes(archive: ZipFile, relative_path: str, payload: bytes) -> None:
    info = ZipInfo(relative_path, date_time=_ZIP_TIMESTAMP)
    info.compress_type = ZIP_STORED
    info.create_system = 3
    info.external_attr = (0o100644 & 0xFFFF) << 16
    archive.writestr(info, payload)


def _validate_zip_info(info: ZipInfo) -> None:
    try:
        _validate_bundle_path(info.filename, allow_manifest=True)
    except ValueError as exc:
        raise DemoInputBundleError(
            "INVALID_DEMO_INPUT_MEMBER",
            f"Bundle contains an unsafe member path: {info.filename}",
        ) from exc
    if info.is_dir():
        raise DemoInputBundleError(
            "INVALID_DEMO_INPUT_MEMBER",
            f"Bundle contains an unexpected directory entry: {info.filename}",
        )
    file_type = (info.external_attr >> 16) & 0o170000
    if file_type == 0o120000:
        raise DemoInputBundleError(
            "INVALID_DEMO_INPUT_MEMBER",
            f"Bundle contains a symbolic link: {info.filename}",
        )
    if info.flag_bits & 0x1:
        raise DemoInputBundleError(
            "INVALID_DEMO_INPUT_MEMBER",
            f"Bundle contains an encrypted member: {info.filename}",
        )


def _verify_installed_files(root: Path, manifest: DemoInputBundleManifest) -> None:
    manifest_path = root / _MANIFEST_NAME
    if not manifest_path.is_file():
        raise DemoInputBundleError(
            "INSTALLED_DEMO_INPUT_MANIFEST_NOT_FOUND",
            f"Installed input has no {_MANIFEST_NAME}: {root}",
        )
    try:
        restored = DemoInputBundleManifest.model_validate_json(
            manifest_path.read_text(encoding="utf-8")
        )
    except ValueError as exc:
        raise DemoInputBundleError(
            "INVALID_INSTALLED_DEMO_INPUT_MANIFEST",
            f"Installed input manifest is invalid: {manifest_path}",
        ) from exc
    if restored != manifest:
        raise DemoInputBundleError(
            "INSTALLED_DEMO_INPUT_IDENTITY_CHANGED",
            "Installed input belongs to a different bundle identity.",
        )
    expected = {_MANIFEST_NAME, *(file.relative_path for file in manifest.files)}
    observed = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
    if observed != expected:
        missing = sorted(expected - observed)
        extra = sorted(observed - expected)
        raise DemoInputBundleError(
            "INSTALLED_DEMO_INPUT_FILE_SET_CHANGED",
            f"Installed files differ from the bundle; missing={missing}, extra={extra}.",
        )
    for entry in manifest.files:
        path = root / entry.relative_path
        if path.stat().st_size != entry.size_bytes:
            raise DemoInputBundleError(
                "INSTALLED_DEMO_INPUT_FILE_SIZE_CHANGED",
                f"Installed input size changed: {entry.relative_path}",
            )
        if _sha256_file(path) != entry.sha256:
            raise DemoInputBundleError(
                "INSTALLED_DEMO_INPUT_FILE_CHANGED",
                f"Installed input hash changed: {entry.relative_path}",
            )


def _verify_installed_sample(root: Path, manifest: DemoInputBundleManifest) -> None:
    sample_manifest_path = (
        root / "sample" / "research_samples" / manifest.sample_id / "manifest.json"
    )
    market_manifest_path = root / "market" / "manifests" / f"{manifest.market_data_version}.json"
    universe_manifest_path = (
        root / "universe" / "manifests" / f"{manifest.universe_data_version}.json"
    )
    identities = (
        (sample_manifest_path, manifest.sample_manifest_sha256),
        (market_manifest_path, manifest.market_manifest_sha256),
        (universe_manifest_path, manifest.universe_manifest_sha256),
    )
    for path, expected_hash in identities:
        if not path.is_file() or _sha256_file(path) != expected_hash:
            raise DemoInputBundleError(
                "INSTALLED_DEMO_INPUT_PARENT_CHANGED",
                f"Installed parent manifest identity changed: {path}",
            )
    bound = load_bound_research_sample(
        sample_root=root / "sample",
        sample_id=manifest.sample_id,
        universe_data_root=root / "universe",
        market_data_root=root / "market",
    )
    if bound.manifest.market_version.source != manifest.source:
        raise DemoInputBundleError(
            "INSTALLED_DEMO_INPUT_SOURCE_CHANGED",
            "Installed sample source differs from the bundle manifest.",
        )


def _installed_result(
    *,
    manifest: DemoInputBundleManifest,
    input_root: Path,
    bundle_sha256: str,
    reused: bool,
) -> InstalledDemoInput:
    return InstalledDemoInput(
        manifest=manifest,
        input_root=input_root,
        sample_root=input_root / "sample",
        market_data_root=input_root / "market",
        universe_data_root=input_root / "universe",
        bundle_sha256=bundle_sha256,
        idempotent_reuse=reused,
    )


def _validate_bundle_path(value: str, *, allow_manifest: bool = False) -> None:
    if not value or "\\" in value or value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        raise ValueError("Bundle paths must be non-empty relative POSIX paths.")
    if any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError("Bundle paths cannot traverse or contain empty segments.")
    if value == _MANIFEST_NAME and not allow_manifest:
        raise ValueError("Payload files cannot replace the bundle manifest.")


def _copy_stream(source: BinaryIO, destination: BinaryIO, chunk_size: int = 1024 * 1024) -> None:
    while chunk := source.read(chunk_size):
        destination.write(chunk)


def _sha256_stream(source: BinaryIO, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    while chunk := source.read(chunk_size):
        digest.update(chunk)
    return digest.hexdigest()


def _sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    with path.open("rb") as source:
        return _sha256_stream(source, chunk_size=chunk_size)
