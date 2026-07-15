"""Structured validation errors shared by data-table validators."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """One machine-readable reason why a table failed validation."""

    code: str
    message: str
    column: str | None = None
    row_labels: tuple[str, ...] = ()

    def __str__(self) -> str:
        location = f" column={self.column}" if self.column else ""
        rows = f" rows={','.join(self.row_labels)}" if self.row_labels else ""
        return f"{self.code}:{location}{rows} {self.message}".strip()


class DataValidationError(ValueError):
    """Raised after collecting all blocking issues found in one table."""

    def __init__(self, table_name: str, issues: Iterable[ValidationIssue]) -> None:
        self.table_name = table_name
        self.issues = tuple(issues)
        details = "; ".join(str(issue) for issue in self.issues)
        super().__init__(f"Validation failed for {table_name}: {details}")
