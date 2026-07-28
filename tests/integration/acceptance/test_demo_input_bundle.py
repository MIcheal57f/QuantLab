from __future__ import annotations

from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest

from ashare_quant.acceptance.demo_input_bundle import (
    DemoInputBundleError,
    export_demo_input_bundle,
    install_demo_input_bundle,
    read_demo_input_bundle_manifest,
)
from ashare_quant.data.research_sample import ResearchSampleBuilder
from tests.integration.data.test_research_sample import (
    CREATED_AT,
    publish_market,
    publish_universe,
    request,
)


def test_bundle_is_deterministic_minimal_and_idempotently_installable(tmp_path: Path) -> None:
    sample_root, market_root, universe_root = _published_sample(tmp_path)
    (market_root / "unreferenced-secret.txt").write_text("must not ship", encoding="utf-8")
    first_path = tmp_path / "bundles" / "input-a.zip"
    second_path = tmp_path / "bundles" / "input-b.zip"

    first = export_demo_input_bundle(
        bundle_id="fixture-demo-input-v1",
        sample_root=sample_root,
        sample_id=request().sample_id,
        market_data_root=market_root,
        universe_data_root=universe_root,
        destination=first_path,
    )
    reused = export_demo_input_bundle(
        bundle_id="fixture-demo-input-v1",
        sample_root=sample_root,
        sample_id=request().sample_id,
        market_data_root=market_root,
        universe_data_root=universe_root,
        destination=first_path,
    )
    second = export_demo_input_bundle(
        bundle_id="fixture-demo-input-v1",
        sample_root=sample_root,
        sample_id=request().sample_id,
        market_data_root=market_root,
        universe_data_root=universe_root,
        destination=second_path,
    )

    assert not first.idempotent_reuse
    assert reused.idempotent_reuse
    assert first.bundle_sha256 == reused.bundle_sha256 == second.bundle_sha256
    assert first_path.read_bytes() == second_path.read_bytes()
    assert len(first.manifest.files) == 19
    assert all("unreferenced-secret" not in file.relative_path for file in first.manifest.files)
    with ZipFile(first_path, "r") as archive:
        assert archive.namelist() == [
            "bundle_manifest.json",
            *(file.relative_path for file in first.manifest.files),
        ]

    installed = install_demo_input_bundle(
        bundle_path=first_path,
        input_root=tmp_path / "installed",
    )
    installed_again = install_demo_input_bundle(
        bundle_path=first_path,
        input_root=tmp_path / "installed",
    )

    assert not installed.idempotent_reuse
    assert installed_again.idempotent_reuse
    assert installed.manifest == read_demo_input_bundle_manifest(first_path)
    assert installed.sample_root == tmp_path / "installed" / "sample"
    assert installed.market_data_root == tmp_path / "installed" / "market"
    assert installed.universe_data_root == tmp_path / "installed" / "universe"


def test_installed_file_tampering_blocks_bundle_reuse(tmp_path: Path) -> None:
    sample_root, market_root, universe_root = _published_sample(tmp_path)
    result = export_demo_input_bundle(
        bundle_id="fixture-demo-input-v1",
        sample_root=sample_root,
        sample_id=request().sample_id,
        market_data_root=market_root,
        universe_data_root=universe_root,
        destination=tmp_path / "input.zip",
    )
    installed = install_demo_input_bundle(
        bundle_path=result.bundle_path,
        input_root=tmp_path / "installed",
    )
    changed = installed.input_root / result.manifest.files[0].relative_path
    with changed.open("ab") as handle:
        handle.write(b"tampered")

    with pytest.raises(DemoInputBundleError) as captured:
        install_demo_input_bundle(
            bundle_path=result.bundle_path,
            input_root=installed.input_root,
        )

    assert captured.value.code == "INSTALLED_DEMO_INPUT_FILE_SIZE_CHANGED"


def test_bundle_member_tampering_is_rejected_before_install(tmp_path: Path) -> None:
    sample_root, market_root, universe_root = _published_sample(tmp_path)
    result = export_demo_input_bundle(
        bundle_id="fixture-demo-input-v1",
        sample_root=sample_root,
        sample_id=request().sample_id,
        market_data_root=market_root,
        universe_data_root=universe_root,
        destination=tmp_path / "input.zip",
    )
    changed_member = result.manifest.files[0].relative_path
    tampered_path = tmp_path / "tampered.zip"
    with (
        ZipFile(result.bundle_path, "r") as source,
        ZipFile(tampered_path, "x", compression=ZIP_STORED) as destination,
    ):
        for info in source.infolist():
            payload = source.read(info)
            if info.filename == changed_member:
                payload += b"tampered"
            destination.writestr(info, payload)

    with pytest.raises(DemoInputBundleError) as captured:
        install_demo_input_bundle(
            bundle_path=tampered_path,
            input_root=tmp_path / "installed",
        )

    assert captured.value.code == "DEMO_INPUT_FILE_SIZE_CHANGED"


def test_changed_raw_request_evidence_blocks_export(tmp_path: Path) -> None:
    sample_root, market_root, universe_root = _published_sample(tmp_path)
    evidence = next(market_root.glob("raw/*/*/attempt=*/requests.jsonl"))
    with evidence.open("ab") as handle:
        handle.write(b"tampered")

    with pytest.raises(DemoInputBundleError) as captured:
        export_demo_input_bundle(
            bundle_id="fixture-demo-input-v1",
            sample_root=sample_root,
            sample_id=request().sample_id,
            market_data_root=market_root,
            universe_data_root=universe_root,
            destination=tmp_path / "input.zip",
        )

    assert captured.value.code == "DEMO_INPUT_SOURCE_CHANGED"


def _published_sample(tmp_path: Path) -> tuple[Path, Path, Path]:
    universe_root = tmp_path / "source-universe"
    market_root = tmp_path / "source-market"
    publish_universe(universe_root)
    builder = ResearchSampleBuilder(
        universe_data_root=universe_root,
        market_data_root=market_root,
        output_root=market_root,
        clock=lambda: CREATED_AT,
    )
    selected = builder.select(request())
    publish_market(market_root, selected)
    builder.build(request())
    return market_root, market_root, universe_root
