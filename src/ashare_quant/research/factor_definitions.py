"""Small, deterministic factor definitions used by the research dataset builder."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, PositiveInt


class FactorDefinitionError(RuntimeError):
    """Stable failure raised when a factor definition cannot be executed."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class FactorKind(StrEnum):
    """Factor implementations available in the V1 registry."""

    MOMENTUM = "momentum"
    REVERSAL = "reversal"


class FactorSpec(BaseModel):
    """Serializable identity used to select one registered factor."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: FactorKind
    lookback_sessions: PositiveInt = Field(le=504)


class FactorMetadata(BaseModel):
    """Auditable metadata emitted by a registered factor implementation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{2,127}$")
    kind: FactorKind
    category: str = Field(min_length=1, max_length=64)
    lookback_sessions: PositiveInt
    higher_is_better: bool
    required_columns: tuple[str, ...]
    formula: str = Field(min_length=1, max_length=256)
    formula_version: str = Field(pattern=r"^[1-9][0-9]*$")


@dataclass(frozen=True, slots=True)
class FactorValues:
    """One factor's values and the historical endpoint used for each row."""

    reference_dates: pd.Series
    reference_adjusted_close: pd.Series
    values: pd.Series


class FactorDefinition(Protocol):
    """Minimal interface needed by the generic research dataset builder."""

    @property
    def metadata(self) -> FactorMetadata:
        """Return immutable factor identity and time-window metadata."""

    def compute(self, panel: pd.DataFrame) -> FactorValues:
        """Compute values without reading labels or future dates."""


class MomentumFactor:
    """Past adjusted-close return, where larger values are preferred."""

    def __init__(self, lookback_sessions: int) -> None:
        self._metadata = FactorMetadata(
            name=f"momentum_{lookback_sessions}",
            kind=FactorKind.MOMENTUM,
            category="momentum",
            lookback_sessions=lookback_sessions,
            higher_is_better=True,
            required_columns=("listing_id", "trading_date", "adjusted_close"),
            formula="adjusted_close(t) / adjusted_close(t-lookback) - 1",
            formula_version="1",
        )

    @property
    def metadata(self) -> FactorMetadata:
        return self._metadata

    def compute(self, panel: pd.DataFrame) -> FactorValues:
        reference_dates, reference_prices, returns = _lagged_returns(
            panel=panel,
            lookback_sessions=self.metadata.lookback_sessions,
            required_columns=self.metadata.required_columns,
        )
        return FactorValues(
            reference_dates=reference_dates,
            reference_adjusted_close=reference_prices,
            values=returns,
        )


class ReversalFactor:
    """Negative past adjusted-close return, where recent losers rank higher."""

    def __init__(self, lookback_sessions: int) -> None:
        self._metadata = FactorMetadata(
            name=f"reversal_{lookback_sessions}",
            kind=FactorKind.REVERSAL,
            category="reversal",
            lookback_sessions=lookback_sessions,
            higher_is_better=True,
            required_columns=("listing_id", "trading_date", "adjusted_close"),
            formula="-(adjusted_close(t) / adjusted_close(t-lookback) - 1)",
            formula_version="1",
        )

    @property
    def metadata(self) -> FactorMetadata:
        return self._metadata

    def compute(self, panel: pd.DataFrame) -> FactorValues:
        reference_dates, reference_prices, returns = _lagged_returns(
            panel=panel,
            lookback_sessions=self.metadata.lookback_sessions,
            required_columns=self.metadata.required_columns,
        )
        return FactorValues(
            reference_dates=reference_dates,
            reference_adjusted_close=reference_prices,
            values=-returns,
        )


_FACTOR_REGISTRY: dict[FactorKind, type[MomentumFactor] | type[ReversalFactor]] = {
    FactorKind.MOMENTUM: MomentumFactor,
    FactorKind.REVERSAL: ReversalFactor,
}


def create_factor(spec: FactorSpec) -> FactorDefinition:
    """Instantiate one registered factor from a serializable specification."""

    implementation = _FACTOR_REGISTRY.get(spec.kind)
    if implementation is None:
        raise FactorDefinitionError(
            "UNREGISTERED_FACTOR",
            f"No factor implementation is registered for {spec.kind}.",
        )
    return implementation(spec.lookback_sessions)


def registered_factor_kinds() -> tuple[FactorKind, ...]:
    """Return factor kinds in deterministic registry order."""

    return tuple(_FACTOR_REGISTRY)


def _lagged_returns(
    *,
    panel: pd.DataFrame,
    lookback_sessions: int,
    required_columns: tuple[str, ...],
) -> tuple[pd.Series, pd.Series, pd.Series]:
    missing = sorted(set(required_columns).difference(panel.columns))
    if missing:
        raise FactorDefinitionError(
            "MISSING_FACTOR_INPUT",
            f"Factor input columns are missing: {missing}",
        )
    if panel.duplicated(["listing_id", "trading_date"]).any():
        raise FactorDefinitionError(
            "DUPLICATE_FACTOR_INPUT",
            "Factor input must be unique by listing and trading date.",
        )
    ordered = panel.sort_values(["listing_id", "trading_date"], kind="stable")
    if not ordered.index.equals(panel.index):
        raise FactorDefinitionError(
            "UNSORTED_FACTOR_INPUT",
            "Factor input must already be sorted by listing and trading date.",
        )
    grouped = panel.groupby("listing_id", sort=False)
    reference_dates = grouped["trading_date"].shift(lookback_sessions)
    reference_prices = grouped["adjusted_close"].shift(lookback_sessions)
    values = panel["adjusted_close"] / reference_prices - 1.0
    finite = values.dropna().map(np.isfinite)
    if not finite.all():
        raise FactorDefinitionError(
            "NON_FINITE_FACTOR_OUTPUT",
            "Registered factor produced a non-finite value.",
        )
    return reference_dates, reference_prices, values
