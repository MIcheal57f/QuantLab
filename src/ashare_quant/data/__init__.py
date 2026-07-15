"""Data contracts, validation, and version-manifest primitives."""

from ashare_quant.data.baostock_source import (
    BaoStockClient,
    BaoStockDataSlice,
    BaoStockDataSource,
    BaoStockResult,
    BaoStockSourceError,
)
from ashare_quant.data.cross_table import CORE_MARKET_TABLES, MarketDataBatchValidator
from ashare_quant.data.csv_adapter import ContractCsvAdapter
from ashare_quant.data.errors import DataValidationError, ValidationIssue
from ashare_quant.data.manifest import (
    DatasetManifest,
    DataVersionManifest,
    FileManifest,
    ValidationStatus,
    build_file_manifest,
    read_manifest,
    write_manifest,
)
from ashare_quant.data.publisher import (
    CsvBatchPublicationRequest,
    CsvBatchPublicationResult,
    CsvBatchPublisher,
    CsvDatasetInput,
    CsvDatasetPublisher,
    CsvPublicationRequest,
    CsvPublicationResult,
)
from ashare_quant.data.schema import SCHEMAS, TableSchema, get_schema
from ashare_quant.data.tushare_source import (
    TushareDataSource,
    TushareMarketDay,
    TushareProClient,
    TushareSourceError,
)

__all__ = [
    "CORE_MARKET_TABLES",
    "SCHEMAS",
    "BaoStockClient",
    "BaoStockDataSlice",
    "BaoStockDataSource",
    "BaoStockResult",
    "BaoStockSourceError",
    "ContractCsvAdapter",
    "CsvBatchPublicationRequest",
    "CsvBatchPublicationResult",
    "CsvBatchPublisher",
    "CsvDatasetInput",
    "CsvDatasetPublisher",
    "CsvPublicationRequest",
    "CsvPublicationResult",
    "DataValidationError",
    "DataVersionManifest",
    "DatasetManifest",
    "FileManifest",
    "MarketDataBatchValidator",
    "TableSchema",
    "TushareDataSource",
    "TushareMarketDay",
    "TushareProClient",
    "TushareSourceError",
    "ValidationIssue",
    "ValidationStatus",
    "build_file_manifest",
    "get_schema",
    "read_manifest",
    "write_manifest",
]
