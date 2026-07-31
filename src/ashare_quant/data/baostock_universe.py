"""Historical index-constituent universes sourced from BaoStock snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from types import MappingProxyType
from zoneinfo import ZoneInfo

import pandas as pd

from ashare_quant.data.baostock_source import (
    SOURCE,
    BaoStockClient,
    BaoStockDataSource,
    BaoStockSourceError,
)
from ashare_quant.data.evidence import ProviderEvidenceSink
from ashare_quant.data.schema import get_schema
from ashare_quant.data.universe import UniverseBatchValidator, minimum_index_member_count

SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class BaoStockUniverseSpec:
    """Provider endpoint and normalized identity for one supported index universe."""

    universe_id: str
    name: str
    benchmark_symbol: str
    endpoint: str
    expected_member_count: int
    component_universes: tuple[str, ...] = ()


SUPPORTED_BAOSTOCK_UNIVERSES = MappingProxyType(
    {
        "csi300": BaoStockUniverseSpec(
            universe_id="CSI300",
            name="沪深300",
            benchmark_symbol="000300.SH",
            endpoint="query_hs300_stocks",
            expected_member_count=300,
        ),
        "csi500": BaoStockUniverseSpec(
            universe_id="CSI500",
            name="中证500",
            benchmark_symbol="000905.SH",
            endpoint="query_zz500_stocks",
            expected_member_count=500,
        ),
        "csi800": BaoStockUniverseSpec(
            universe_id="CSI800",
            name="中证800",
            benchmark_symbol="000906.SH",
            endpoint="query_hs300_stocks+query_zz500_stocks",
            expected_member_count=800,
            component_universes=("csi300", "csi500"),
        ),
        "sse50": BaoStockUniverseSpec(
            universe_id="SSE50",
            name="上证50",
            benchmark_symbol="000016.SH",
            endpoint="query_sz50_stocks",
            expected_member_count=50,
        ),
    }
)


@dataclass(frozen=True, slots=True)
class BaoStockUniverseSlice:
    """Normalized bounded membership history and its supporting listing identities."""

    instruments: pd.DataFrame
    universes: pd.DataFrame
    universe_memberships: pd.DataFrame
    provider_snapshot_count: int
    distinct_composition_count: int
    source_request_hash: str


@dataclass(frozen=True, slots=True)
class BaoStockUniverseRevision:
    """One provider constituent snapshot returned for a bounded query date."""

    universe: str
    query_date: date
    effective_date: date
    members: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _CompositionRevision:
    effective_date: date
    members: frozenset[str]


class BaoStockUniverseSource(BaoStockDataSource):
    """Load bounded historical index membership without using today's constituents."""

    def __init__(
        self,
        client: BaoStockClient,
        *,
        evidence_sink: ProviderEvidenceSink | None = None,
    ) -> None:
        super().__init__(client, evidence_sink=evidence_sink)

    @classmethod
    def from_installed(
        cls, *, evidence_sink: ProviderEvidenceSink | None = None
    ) -> BaoStockUniverseSource:
        try:
            import baostock as bs
        except ImportError as exc:
            raise BaoStockSourceError(
                "BAOSTOCK_DEPENDENCY_MISSING",
                "Install the optional 'baostock' dependency group.",
            ) from exc
        return cls(bs, evidence_sink=evidence_sink)

    def load_history(
        self,
        *,
        universe: str,
        start_date: date,
        end_date: date,
        data_version: str,
        system_available_at: datetime,
    ) -> BaoStockUniverseSlice:
        """Fetch revisions backwards, coalesce equal snapshots, and build intervals."""

        spec = _resolve_spec(universe)
        if end_date < start_date:
            raise BaoStockSourceError(
                "INVALID_UNIVERSE_DATE_RANGE",
                "end_date cannot precede start_date.",
            )
        fetched_at = _as_utc(system_available_at)
        self._login()
        failed = False
        try:
            component_keys = spec.component_universes or (universe,)
            component_revisions = tuple(
                self._load_revisions(
                    spec=_resolve_spec(component),
                    start_date=start_date,
                    end_date=end_date,
                )
                for component in component_keys
            )
            provider_snapshot_count = sum(len(items) for items in component_revisions)
            instruments = self._load_master_instruments(
                member_codes=frozenset().union(
                    *(
                        revision.members
                        for revisions in component_revisions
                        for revision in revisions
                    )
                ),
                data_version=data_version,
                fetched_at=fetched_at,
            )
            for component, revisions in zip(component_keys, component_revisions, strict=True):
                _validate_explained_component_shortfalls(
                    spec=_resolve_spec(component),
                    revisions=revisions,
                    instruments=instruments,
                )
            revisions = (
                _combine_component_revisions(
                    spec=spec,
                    component_revisions=component_revisions,
                )
                if spec.component_universes
                else component_revisions[0]
            )
            compositions = _coalesce_compositions(revisions)
            universes = _build_universe_frame(
                spec=spec,
                start_date=start_date,
                end_date=end_date,
                data_version=data_version,
                fetched_at=fetched_at,
            )
            memberships = _build_membership_frame(
                spec=spec,
                compositions=compositions,
                instruments=instruments,
                start_date=start_date,
                end_date=end_date,
                data_version=data_version,
                fetched_at=fetched_at,
            )
            tables = {
                "instruments": instruments,
                "universes": universes,
                "universe_memberships": memberships,
            }
            UniverseBatchValidator().validate(tables)
            return BaoStockUniverseSlice(
                instruments=instruments,
                universes=universes,
                universe_memberships=memberships,
                provider_snapshot_count=provider_snapshot_count,
                distinct_composition_count=len(compositions),
                source_request_hash=universe_source_request_hash(
                    universe=universe,
                    start_date=start_date,
                    end_date=end_date,
                ),
            )
        except BaseException:
            failed = True
            raise
        finally:
            self._logout(ignore_error=failed)

    def load_revision(
        self,
        *,
        universe: str,
        query_date: date,
    ) -> BaoStockUniverseRevision:
        """Fetch exactly one constituent revision for recoverable orchestration."""

        spec = _resolve_spec(universe)
        if spec.component_universes:
            raise BaoStockSourceError(
                "COMPOSITE_REVISION_NOT_DIRECTLY_FETCHABLE",
                f"Fetch {spec.universe_id} component revisions independently.",
            )
        self._login()
        failed = False
        try:
            revision = self._request_revision(spec=spec, query_date=query_date)
            return BaoStockUniverseRevision(
                universe=universe,
                query_date=query_date,
                effective_date=revision.effective_date,
                members=tuple(sorted(revision.members)),
            )
        except BaseException:
            failed = True
            raise
        finally:
            self._logout(ignore_error=failed)

    def load_master_instruments(
        self,
        *,
        member_codes: frozenset[str],
        data_version: str,
        system_available_at: datetime,
    ) -> pd.DataFrame:
        """Fetch the stock master once after all revision checkpoints are complete."""

        fetched_at = _as_utc(system_available_at)
        self._login()
        failed = False
        try:
            return self._load_master_instruments(
                member_codes=member_codes,
                data_version=data_version,
                fetched_at=fetched_at,
            )
        except BaseException:
            failed = True
            raise
        finally:
            self._logout(ignore_error=failed)

    def _load_revisions(
        self,
        *,
        spec: BaoStockUniverseSpec,
        start_date: date,
        end_date: date,
    ) -> tuple[_CompositionRevision, ...]:
        revisions: list[_CompositionRevision] = []
        cursor = end_date
        visited: set[date] = set()
        while True:
            if cursor in visited:
                raise BaoStockSourceError(
                    "UNIVERSE_REVISION_CYCLE",
                    f"Provider revision traversal repeated {cursor}.",
                    endpoint=spec.endpoint,
                )
            visited.add(cursor)
            revision = self._request_revision(spec=spec, query_date=cursor)
            revisions.append(revision)
            if revision.effective_date <= start_date:
                break
            next_cursor = revision.effective_date - timedelta(days=1)
            if next_cursor >= cursor:
                raise BaoStockSourceError(
                    "UNIVERSE_REVISION_NO_PROGRESS",
                    "Provider revision traversal did not move backwards.",
                    endpoint=spec.endpoint,
                )
            cursor = next_cursor
            if len(revisions) > 1024:
                raise BaoStockSourceError(
                    "TOO_MANY_UNIVERSE_REVISIONS",
                    "Universe history exceeded the defensive revision limit.",
                    endpoint=spec.endpoint,
                )
        return tuple(sorted(revisions, key=lambda revision: revision.effective_date))

    def _request_revision(
        self,
        *,
        spec: BaoStockUniverseSpec,
        query_date: date,
    ) -> _CompositionRevision:
        raw = self._request(
            spec.endpoint,
            required_columns={"updateDate", "code", "code_name"},
            required_nonempty=True,
            date=query_date.isoformat(),
        )
        return _parse_revision_frame(raw=raw, spec=spec, query_date=query_date)

    def _load_master_instruments(
        self,
        *,
        member_codes: frozenset[str],
        data_version: str,
        fetched_at: datetime,
    ) -> pd.DataFrame:
        raw = self._request(
            "query_stock_basic",
            required_columns={"code", "code_name", "ipoDate", "outDate", "type", "status"},
            required_nonempty=True,
        )
        normalized_codes = raw["code"].map(_normalize_provider_code_or_none)
        selected = raw.loc[normalized_codes.isin(member_codes)].copy()
        selected.loc[:, "_normalized_code"] = normalized_codes.loc[selected.index]
        if selected["_normalized_code"].duplicated(keep=False).any():
            raise BaoStockSourceError(
                "DUPLICATE_MASTER_INSTRUMENT",
                "Provider master data maps one constituent code more than once.",
                endpoint="query_stock_basic",
            )
        observed = frozenset(selected["_normalized_code"])
        missing = sorted(member_codes - observed)
        if missing:
            raise BaoStockSourceError(
                "UNIVERSE_MEMBER_WITHOUT_INSTRUMENT",
                f"Constituents are absent from stock_basic: {', '.join(missing[:20])}",
                endpoint="query_stock_basic",
            )

        rows: list[dict[str, object]] = []
        for record in selected.to_dict("records"):
            code = str(record["_normalized_code"])
            if str(record["type"]).strip() != "1":
                raise BaoStockSourceError(
                    "UNSUPPORTED_UNIVERSE_MEMBER_TYPE",
                    f"{code} is not a common stock.",
                    endpoint="query_stock_basic",
                )
            exchange, ticker, symbol = _code_identity(code)
            list_date = _parse_provider_date(
                record["ipoDate"],
                "query_stock_basic",
                "ipoDate",
            )
            delist_date = _parse_nullable_provider_date(
                record["outDate"],
                "query_stock_basic",
                "outDate",
            )
            rows.append(
                {
                    "listing_id": f"{exchange}:{ticker}:{list_date:%Y%m%d}",
                    "symbol": symbol,
                    "ticker": ticker,
                    "exchange": exchange,
                    "asset_type": "COMMON_STOCK",
                    "name": str(record["code_name"]).strip(),
                    "list_date": list_date,
                    "delist_date": delist_date,
                    "board": None,
                    "lot_size": 100,
                    "price_tick": "0.01",
                    "currency": "CNY",
                    "source": SOURCE,
                    "source_symbol": code,
                    "market_available_at": fetched_at,
                    "system_available_at": fetched_at,
                    "data_version": data_version,
                }
            )
        frame = pd.DataFrame(rows, columns=get_schema("instruments").column_names)
        frame = frame.sort_values("listing_id", kind="stable").reset_index(drop=True)
        return get_schema("instruments").validate(frame)


def universe_source_request_hash(
    *,
    universe: str,
    start_date: date,
    end_date: date,
) -> str:
    spec = _resolve_spec(universe)
    payload = {
        "adapter_contract": "baostock-universe-v1",
        "end_date": end_date.isoformat(),
        "source": SOURCE,
        "source_identifier": spec.endpoint,
        "start_date": start_date.isoformat(),
        "universe_id": spec.universe_id,
    }
    encoded = json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _parse_revision_frame(
    *,
    raw: pd.DataFrame,
    spec: BaoStockUniverseSpec,
    query_date: date,
) -> _CompositionRevision:
    if raw["code"].duplicated(keep=False).any():
        raise BaoStockSourceError(
            "DUPLICATE_UNIVERSE_MEMBER",
            "Provider returned a duplicate constituent code.",
            endpoint=spec.endpoint,
        )
    update_dates = {
        _parse_provider_date(value, spec.endpoint, "updateDate") for value in raw["updateDate"]
    }
    if len(update_dates) != 1:
        raise BaoStockSourceError(
            "AMBIGUOUS_UNIVERSE_REVISION",
            "One constituent snapshot must have exactly one updateDate.",
            endpoint=spec.endpoint,
        )
    revision_date = update_dates.pop()
    if revision_date > query_date:
        raise BaoStockSourceError(
            "FUTURE_UNIVERSE_REVISION",
            f"Provider revision {revision_date} is after query date {query_date}.",
            endpoint=spec.endpoint,
        )
    members = frozenset(_normalize_stock_code(value) for value in raw["code"])
    minimum_count = minimum_index_member_count(spec.expected_member_count)
    if not minimum_count <= len(members) <= spec.expected_member_count:
        raise BaoStockSourceError(
            "UNEXPECTED_UNIVERSE_SIZE",
            f"{spec.universe_id} expected {minimum_count}.."
            f"{spec.expected_member_count} members, observed {len(members)}.",
            endpoint=spec.endpoint,
        )
    return _CompositionRevision(effective_date=revision_date, members=members)


def _coalesce_compositions(
    revisions: tuple[_CompositionRevision, ...],
) -> tuple[_CompositionRevision, ...]:
    compositions: list[_CompositionRevision] = []
    for revision in revisions:
        if not compositions or revision.members != compositions[-1].members:
            compositions.append(revision)
    return tuple(compositions)


def _combine_component_revisions(
    *,
    spec: BaoStockUniverseSpec,
    component_revisions: tuple[tuple[_CompositionRevision, ...], ...],
) -> tuple[_CompositionRevision, ...]:
    if not component_revisions or any(not items for items in component_revisions):
        raise BaoStockSourceError(
            "EMPTY_COMPOSITE_UNIVERSE_COMPONENT",
            f"{spec.universe_id} requires a non-empty history for every component.",
        )
    effective_dates = sorted(
        {revision.effective_date for items in component_revisions for revision in items}
    )
    combined: list[_CompositionRevision] = []
    for effective_date in effective_dates:
        active_components: list[frozenset[str]] = []
        for revisions in component_revisions:
            eligible = [
                revision for revision in revisions if revision.effective_date <= effective_date
            ]
            if not eligible:
                break
            active_components.append(eligible[-1].members)
        if len(active_components) != len(component_revisions):
            continue
        total_members = sum(len(members) for members in active_components)
        union = frozenset().union(*active_components)
        if len(union) != total_members:
            raise BaoStockSourceError(
                "COMPOSITE_UNIVERSE_OVERLAP",
                f"{spec.universe_id} components overlap on {effective_date}.",
            )
        minimum_count = minimum_index_member_count(spec.expected_member_count)
        if not minimum_count <= len(union) <= spec.expected_member_count:
            raise BaoStockSourceError(
                "UNEXPECTED_UNIVERSE_SIZE",
                f"{spec.universe_id} expected {minimum_count}.."
                f"{spec.expected_member_count} members, observed {len(union)} "
                f"on {effective_date}.",
            )
        combined.append(_CompositionRevision(effective_date=effective_date, members=union))
    if not combined:
        raise BaoStockSourceError(
            "EMPTY_COMPOSITE_UNIVERSE_HISTORY",
            f"{spec.universe_id} components do not share a bounded history.",
        )
    return tuple(combined)


def _validate_explained_component_shortfalls(
    *,
    spec: BaoStockUniverseSpec,
    revisions: tuple[_CompositionRevision, ...],
    instruments: pd.DataFrame,
) -> None:
    """Reject small provider gaps unless listing lifecycles explain the vacant slots."""

    compositions = _coalesce_compositions(revisions)
    instrument_by_code = instruments.set_index("source_symbol")
    for index, composition in enumerate(compositions):
        if len(composition.members) == spec.expected_member_count:
            continue
        shortfall = spec.expected_member_count - len(composition.members)
        previous = next(
            (
                candidate
                for candidate in reversed(compositions[:index])
                if len(candidate.members) == spec.expected_member_count
            ),
            None,
        )
        following = next(
            (
                candidate
                for candidate in compositions[index + 1 :]
                if len(candidate.members) == spec.expected_member_count
            ),
            None,
        )
        if previous is None or following is None:
            raise BaoStockSourceError(
                "UNEXPLAINED_UNIVERSE_SHORTFALL",
                f"{spec.universe_id}@{composition.effective_date} has {shortfall} "
                "vacant slots without full compositions on both sides.",
                endpoint=spec.endpoint,
            )
        removed = previous.members - composition.members
        entered = composition.members - previous.members
        added = following.members - composition.members
        removed_dates = instrument_by_code.loc[list(removed), "delist_date"]
        entered_dates = instrument_by_code.loc[list(entered), "list_date"]
        added_dates = instrument_by_code.loc[list(added), "list_date"]
        delisted_removed = removed_dates.notna() & (removed_dates <= composition.effective_date)
        listed_replacements = entered_dates <= composition.effective_date
        explained = (
            len(removed) - int(delisted_removed.sum()) <= int(listed_replacements.sum())
            and len(added) >= shortfall
            and (added_dates > composition.effective_date).all()
        )
        if not explained:
            raise BaoStockSourceError(
                "UNEXPLAINED_UNIVERSE_SHORTFALL",
                f"{spec.universe_id}@{composition.effective_date} has {shortfall} "
                "vacant slots that are not bounded by delisted and newly listed members.",
                endpoint=spec.endpoint,
            )


def _build_universe_frame(
    *,
    spec: BaoStockUniverseSpec,
    start_date: date,
    end_date: date,
    data_version: str,
    fetched_at: datetime,
) -> pd.DataFrame:
    frame = pd.DataFrame(
        [
            {
                "universe_id": spec.universe_id,
                "name": spec.name,
                "universe_type": "INDEX_CONSTITUENTS",
                "benchmark_symbol": spec.benchmark_symbol,
                "expected_member_count": spec.expected_member_count,
                "coverage_start": start_date,
                "coverage_end": end_date,
                "source": SOURCE,
                "source_identifier": spec.endpoint,
                "market_available_at": _market_start(start_date),
                "system_available_at": fetched_at,
                "data_version": data_version,
            }
        ],
        columns=get_schema("universes").column_names,
    )
    return get_schema("universes").validate(frame)


def _build_membership_frame(
    *,
    spec: BaoStockUniverseSpec,
    compositions: tuple[_CompositionRevision, ...],
    instruments: pd.DataFrame,
    start_date: date,
    end_date: date,
    data_version: str,
    fetched_at: datetime,
) -> pd.DataFrame:
    listing_by_code = instruments.set_index("source_symbol")["listing_id"].to_dict()
    lifetime_by_code = instruments.set_index("source_symbol")[["list_date", "delist_date"]]
    intervals_by_listing: dict[str, list[tuple[date, date]]] = {}
    for index, composition in enumerate(compositions):
        interval_start = max(start_date, composition.effective_date)
        next_start = (
            compositions[index + 1].effective_date
            if index + 1 < len(compositions)
            else end_date + timedelta(days=1)
        )
        interval_end = min(end_date, next_start - timedelta(days=1))
        if interval_end < interval_start:
            continue
        for code in composition.members:
            listing_id = str(listing_by_code[code])
            lifetime = lifetime_by_code.loc[code]
            bounded_start = max(interval_start, lifetime["list_date"])
            bounded_end = interval_end
            if pd.notna(lifetime["delist_date"]):
                bounded_end = min(bounded_end, lifetime["delist_date"])
            if bounded_end < bounded_start:
                continue
            intervals = intervals_by_listing.setdefault(listing_id, [])
            if intervals and intervals[-1][1] + timedelta(days=1) == bounded_start:
                intervals[-1] = (intervals[-1][0], bounded_end)
            else:
                intervals.append((bounded_start, bounded_end))

    rows = [
        {
            "universe_id": spec.universe_id,
            "listing_id": listing_id,
            "effective_from": effective_from,
            "effective_to": effective_to,
            "market_available_at": _market_start(effective_from),
            "system_available_at": fetched_at,
            "source": SOURCE,
            "data_version": data_version,
        }
        for listing_id, intervals in intervals_by_listing.items()
        for effective_from, effective_to in intervals
    ]
    frame = pd.DataFrame(rows, columns=get_schema("universe_memberships").column_names)
    frame = frame.sort_values(
        ["effective_from", "listing_id"],
        kind="stable",
    ).reset_index(drop=True)
    return get_schema("universe_memberships").validate(frame)


def _resolve_spec(universe: str) -> BaoStockUniverseSpec:
    key = universe.strip().lower()
    try:
        return SUPPORTED_BAOSTOCK_UNIVERSES[key]
    except KeyError as exc:
        supported = ", ".join(sorted(SUPPORTED_BAOSTOCK_UNIVERSES))
        raise BaoStockSourceError(
            "UNSUPPORTED_BAOSTOCK_UNIVERSE",
            f"Supported universes: {supported}.",
        ) from exc


def _normalize_provider_code_or_none(value: object) -> str | None:
    try:
        return _normalize_stock_code(value)
    except BaoStockSourceError:
        return None


def _normalize_stock_code(value: object) -> str:
    code = str(value).strip().lower()
    if len(code) != 9 or code[2] != "." or code[:2] not in {"sh", "sz"}:
        raise BaoStockSourceError(
            "INVALID_UNIVERSE_MEMBER_CODE",
            f"Expected sh.600000 or sz.000001, observed {value!r}.",
        )
    ticker = code[3:]
    if len(ticker) != 6 or not ticker.isdigit():
        raise BaoStockSourceError(
            "INVALID_UNIVERSE_MEMBER_CODE",
            f"Expected a six-digit ticker, observed {value!r}.",
        )
    return code


def _code_identity(code: str) -> tuple[str, str, str]:
    prefix, ticker = code.split(".")
    exchange = "SSE" if prefix == "sh" else "SZSE"
    suffix = "SH" if exchange == "SSE" else "SZ"
    return exchange, ticker, f"{ticker}.{suffix}"


def _parse_provider_date(value: object, endpoint: str, column: str) -> date:
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise BaoStockSourceError(
            "INVALID_PROVIDER_DATE",
            f"Invalid {column}: {value!r}",
            endpoint=endpoint,
        ) from exc


def _parse_nullable_provider_date(
    value: object,
    endpoint: str,
    column: str,
) -> date | None:
    text = str(value).strip() if value is not None else ""
    if not text:
        return None
    return _parse_provider_date(text, endpoint, column)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise BaoStockSourceError(
            "NAIVE_SYSTEM_TIMESTAMP",
            "system_available_at must include a timezone.",
        )
    return value.astimezone(UTC)


def _market_start(value: date) -> datetime:
    return datetime.combine(value, time.min, tzinfo=SHANGHAI).astimezone(UTC)
