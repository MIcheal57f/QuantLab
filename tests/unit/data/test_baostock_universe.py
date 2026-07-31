from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from ashare_quant.data.baostock_source import BaoStockSourceError
from ashare_quant.data.baostock_universe import BaoStockUniverseSource
from ashare_quant.data.evidence import ProviderRequestEvidence
from ashare_quant.data.universe import UniverseRepository

VERSION = "v20240621-csi300"
START = date(2024, 5, 20)
END = date(2024, 6, 21)
FETCHED_AT = datetime(2024, 7, 1, tzinfo=UTC)
BASE_CODES = tuple(f"sh.{ticker:06d}" for ticker in range(600000, 600300))
ADDED_CODES = tuple(f"sh.{ticker:06d}" for ticker in range(601000, 601012))
REMOVED_CODES = BASE_CODES[:12]
RETAINED_CODES = BASE_CODES[12:]
NEW_CODES = RETAINED_CODES + ADDED_CODES
CSI500_CODES = tuple(f"sz.{ticker:06d}" for ticker in range(100000, 100500))


class FakeResult:
    def __init__(
        self,
        fields: list[str] | None = None,
        rows: list[list[str]] | None = None,
        *,
        error_code: str = "0",
        error_msg: str = "success",
    ) -> None:
        self.fields = fields or []
        self.rows = rows or []
        self.error_code = error_code
        self.error_msg = error_msg
        self._index = -1

    def next(self) -> bool:
        self._index += 1
        return self._index < len(self.rows)

    def get_row_data(self) -> list[str]:
        return self.rows[self._index]


class FakeUniverseClient:
    def __init__(self) -> None:
        self.login_count = 0
        self.logout_count = 0
        self.snapshot_calls: list[str] = []
        self.snapshots = {
            "2024-06-21": ("2024-06-17", NEW_CODES),
            "2024-06-16": ("2024-06-10", BASE_CODES),
            "2024-06-09": ("2024-06-03", BASE_CODES),
            "2024-06-02": ("2024-05-27", BASE_CODES),
            "2024-05-26": ("2024-05-20", BASE_CODES),
        }
        self.master_rows = [
            [code, f"Stock {code}", "2000-01-01", "", "1", "1"]
            for code in BASE_CODES + ADDED_CODES + CSI500_CODES
        ]

    def login(self) -> FakeResult:
        self.login_count += 1
        return FakeResult()

    def logout(self) -> FakeResult:
        self.logout_count += 1
        return FakeResult()

    def query_hs300_stocks(self, **kwargs: object) -> FakeResult:
        query_date = str(kwargs["date"])
        self.snapshot_calls.append(query_date)
        update_date, codes = self.snapshots[query_date]
        return FakeResult(
            ["updateDate", "code", "code_name"],
            [[update_date, code, f"Member {code}"] for code in codes],
        )

    def query_zz500_stocks(self, **kwargs: object) -> FakeResult:
        query_date = str(kwargs["date"])
        self.snapshot_calls.append(f"csi500:{query_date}")
        update_date, _ = self.snapshots[query_date]
        return FakeResult(
            ["updateDate", "code", "code_name"],
            [[update_date, code, f"Member {code}"] for code in CSI500_CODES],
        )

    def query_stock_basic(self, **kwargs: object) -> FakeResult:
        assert kwargs == {}
        return FakeResult(
            ["code", "code_name", "ipoDate", "outDate", "type", "status"],
            self.master_rows,
        )


class CollectingEvidenceSink:
    def __init__(self) -> None:
        self.records: list[ProviderRequestEvidence] = []

    def record(self, evidence: ProviderRequestEvidence) -> None:
        self.records.append(evidence)


def load_history(client: FakeUniverseClient, sink: CollectingEvidenceSink | None = None):
    return BaoStockUniverseSource(client, evidence_sink=sink).load_history(
        universe="csi300",
        start_date=START,
        end_date=END,
        data_version=VERSION,
        system_available_at=FETCHED_AT,
    )


def test_historical_snapshots_become_bounded_membership_intervals() -> None:
    client = FakeUniverseClient()
    sink = CollectingEvidenceSink()

    result = load_history(client, sink)

    assert result.provider_snapshot_count == 5
    assert result.distinct_composition_count == 2
    assert len(result.instruments) == 312
    assert len(result.universe_memberships) == 312
    assert client.snapshot_calls == [
        "2024-06-21",
        "2024-06-16",
        "2024-06-09",
        "2024-06-02",
        "2024-05-26",
    ]
    assert client.login_count == 1
    assert client.logout_count == 1
    assert [record.endpoint for record in sink.records] == [
        "query_hs300_stocks",
        "query_hs300_stocks",
        "query_hs300_stocks",
        "query_hs300_stocks",
        "query_hs300_stocks",
        "query_stock_basic",
    ]

    membership = result.universe_memberships.set_index("listing_id")
    assert membership.loc["SSE:600000:20000101", "effective_to"] == date(2024, 6, 16)
    assert membership.loc["SSE:601000:20000101", "effective_from"] == date(2024, 6, 17)
    assert membership.loc["SSE:600012:20000101", "effective_from"] == START
    assert membership.loc["SSE:600012:20000101", "effective_to"] == END


def test_repository_proves_removed_members_do_not_leak_into_later_dates() -> None:
    result = load_history(FakeUniverseClient())
    repository = UniverseRepository(
        instruments=result.instruments,
        universes=result.universes,
        memberships=result.universe_memberships,
    )

    before = repository.members(
        universe_id="CSI300",
        on_date=date(2024, 6, 14),
        data_version=VERSION,
        as_of=datetime(2024, 6, 14, 8, tzinfo=UTC),
    )
    after = repository.members(
        universe_id="CSI300",
        on_date=date(2024, 6, 18),
        data_version=VERSION,
        as_of=datetime(2024, 6, 18, 8, tzinfo=UTC),
    )

    assert "600000.SH" in set(before["symbol"])
    assert "600000.SH" not in set(after["symbol"])
    assert "601000.SH" not in set(before["symbol"])
    assert "601000.SH" in set(after["symbol"])
    assert len(before) == len(after) == 300


def test_unexplained_constituent_shortfall_is_rejected() -> None:
    client = FakeUniverseClient()
    update_date, codes = client.snapshots["2024-06-21"]
    client.snapshots["2024-06-21"] = (update_date, codes[:-1])

    with pytest.raises(BaoStockSourceError) as captured:
        load_history(client)

    assert captured.value.code == "UNEXPLAINED_UNIVERSE_SHORTFALL"
    assert client.logout_count == 1


def test_temporary_vacancy_is_accepted_when_listing_lifecycles_explain_it() -> None:
    client = FakeUniverseClient()
    outgoing = BASE_CODES[-1]
    incoming = ADDED_CODES[0]
    short = BASE_CODES[:-1]
    client.snapshots = {
        "2024-06-21": ("2024-06-17", (*short, incoming)),
        "2024-06-16": ("2024-06-10", short),
        "2024-06-09": ("2024-06-03", BASE_CODES),
        "2024-06-02": ("2024-05-27", BASE_CODES),
        "2024-05-26": ("2024-05-20", BASE_CODES),
    }
    for row in client.master_rows:
        if row[0] == outgoing:
            row[3] = "2024-06-09"
        elif row[0] == incoming:
            row[2] = "2024-06-11"

    result = load_history(client)
    repository = UniverseRepository(
        instruments=result.instruments,
        universes=result.universes,
        memberships=result.universe_memberships,
    )
    members = repository.members(
        universe_id="CSI300",
        on_date=date(2024, 6, 14),
        data_version=VERSION,
        as_of=datetime(2024, 6, 14, 8, tzinfo=UTC),
    )

    assert len(members) == 299
    assert outgoing.replace("sh.", "") + ".SH" not in set(members["symbol"])
    assert incoming.replace("sh.", "") + ".SH" not in set(members["symbol"])
    assert result.distinct_composition_count == 3


def test_shortfall_above_one_percent_is_rejected_before_master_fetch() -> None:
    client = FakeUniverseClient()
    update_date, codes = client.snapshots["2024-06-21"]
    client.snapshots["2024-06-21"] = (update_date, codes[:-4])

    with pytest.raises(BaoStockSourceError) as captured:
        load_history(client)

    assert captured.value.code == "UNEXPECTED_UNIVERSE_SIZE"
    assert client.logout_count == 1


def test_member_missing_from_stock_master_is_rejected() -> None:
    client = FakeUniverseClient()
    client.master_rows = [row for row in client.master_rows if row[0] != ADDED_CODES[-1]]

    with pytest.raises(BaoStockSourceError) as captured:
        load_history(client)

    assert captured.value.code == "UNIVERSE_MEMBER_WITHOUT_INSTRUMENT"


def test_csi800_combines_point_in_time_csi300_and_csi500_histories() -> None:
    client = FakeUniverseClient()

    result = BaoStockUniverseSource(client).load_history(
        universe="csi800",
        start_date=START,
        end_date=END,
        data_version="v20240621-csi800",
        system_available_at=FETCHED_AT,
    )

    assert result.provider_snapshot_count == 10
    assert result.distinct_composition_count == 2
    assert len(result.instruments) == 812
    repository = UniverseRepository(
        instruments=result.instruments,
        universes=result.universes,
        memberships=result.universe_memberships,
    )
    before = repository.members(
        universe_id="CSI800",
        on_date=date(2024, 6, 14),
        data_version="v20240621-csi800",
        as_of=datetime(2024, 6, 14, 8, tzinfo=UTC),
    )
    after = repository.members(
        universe_id="CSI800",
        on_date=date(2024, 6, 18),
        data_version="v20240621-csi800",
        as_of=datetime(2024, 6, 18, 8, tzinfo=UTC),
    )
    assert len(before) == len(after) == 800
    assert "600000.SH" in set(before["symbol"])
    assert "600000.SH" not in set(after["symbol"])
    assert set(before["symbol"]) >= {"100000.SZ", "100499.SZ"}


def test_csi800_rejects_overlapping_component_members() -> None:
    client = FakeUniverseClient()
    overlapping = (BASE_CODES[0], *CSI500_CODES[1:])

    def overlapping_snapshot(**kwargs: object) -> FakeResult:
        query_date = str(kwargs["date"])
        update_date, _ = client.snapshots[query_date]
        return FakeResult(
            ["updateDate", "code", "code_name"],
            [[update_date, code, code] for code in overlapping],
        )

    client.query_zz500_stocks = overlapping_snapshot  # type: ignore[method-assign]

    with pytest.raises(BaoStockSourceError) as captured:
        BaoStockUniverseSource(client).load_history(
            universe="csi800",
            start_date=START,
            end_date=END,
            data_version="v20240621-csi800-overlap",
            system_available_at=FETCHED_AT,
        )

    assert captured.value.code == "COMPOSITE_UNIVERSE_OVERLAP"


def test_ambiguous_or_future_revision_is_rejected() -> None:
    client = FakeUniverseClient()

    def ambiguous_snapshot(**kwargs: object) -> FakeResult:
        query_date = str(kwargs["date"])
        update_date, codes = client.snapshots[query_date]
        rows = [[update_date, code, code] for code in codes]
        rows[0][0] = "2024-06-22"
        return FakeResult(["updateDate", "code", "code_name"], rows)

    client.query_hs300_stocks = ambiguous_snapshot  # type: ignore[method-assign]

    with pytest.raises(BaoStockSourceError) as captured:
        load_history(client)

    assert captured.value.code == "AMBIGUOUS_UNIVERSE_REVISION"


def test_unsupported_universe_and_invalid_range_fail_before_login() -> None:
    client = FakeUniverseClient()
    source = BaoStockUniverseSource(client)

    with pytest.raises(BaoStockSourceError) as unsupported:
        source.load_history(
            universe="unknown",
            start_date=START,
            end_date=END,
            data_version=VERSION,
            system_available_at=FETCHED_AT,
        )
    assert unsupported.value.code == "UNSUPPORTED_BAOSTOCK_UNIVERSE"

    with pytest.raises(BaoStockSourceError) as invalid_range:
        source.load_history(
            universe="csi300",
            start_date=END,
            end_date=START,
            data_version=VERSION,
            system_available_at=FETCHED_AT,
        )
    assert invalid_range.value.code == "INVALID_UNIVERSE_DATE_RANGE"
    assert client.login_count == 0
