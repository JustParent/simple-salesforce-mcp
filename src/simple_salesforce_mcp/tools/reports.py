"""Report tools: list, describe (introspect), and save (create/edit, confirm-gated).

Reads and saves Salesforce report definitions through SOQL on ``Report`` /
``Folder`` and the Analytics Reports REST API (``/analytics/reports``), without
running the report. ``save_report`` modifies report definitions so it is
confirm-gated.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Literal

from mcp.types import Tool, ToolAnnotations

from ..formatting import to_compact_json
from ..sf_client import SalesforceApiError, SalesforceClient
from ._confirm import check_confirm

REPORT_SECTIONS: tuple[str, ...] = (
    "filters",
    "formulas",
    "columns",
    "groupings",
    "aggregates",
    "buckets",
    "chart",
    "sorting",
    "available_fields",
)

DEFAULT_REPORT_SECTIONS: tuple[str, ...] = (
    "filters",
    "formulas",
    "columns",
    "groupings",
    "aggregates",
    "buckets",
    "chart",
    "sorting",
)

_STRUCTURAL_SECTIONS = frozenset(DEFAULT_REPORT_SECTIONS)
_SECTION_ALIASES = {"availableFields": "available_fields"}

REPORT_LIST_FIELDS: tuple[str, ...] = (
    "Id",
    "Name",
    "DeveloperName",
    "NamespacePrefix",
    "Description",
    "FolderName",
    "Format",
    "LastRunDate",
    "LastModifiedDate",
    "CreatedDate",
    "OwnerId",
)

REPORT_FORMATS: dict[str, str] = {
    "tabular": "Tabular",
    "summary": "Summary",
    "matrix": "Matrix",
    "multiblock": "MultiBlock",
    "multi-block": "MultiBlock",
    "multi_block": "MultiBlock",
    "joined": "MultiBlock",
}

ANALYTICS_FORMATS: dict[str, str] = {
    "tabular": "TABULAR",
    "summary": "SUMMARY",
    "matrix": "MATRIX",
    "multiblock": "MULTI_BLOCK",
    "multi-block": "MULTI_BLOCK",
    "multi_block": "MULTI_BLOCK",
    "joined": "MULTI_BLOCK",
}

SUMMARY_FORMULA_TYPES = frozenset({"number", "currency", "percent"})
ROW_FORMULA_TYPES = frozenset({"date", "datetime", "number", "text"})
FORMULA_GROUP_TYPES = frozenset({"all", "custom", "grand_total"})

METADATA_KEYS_TO_STRIP: tuple[str, ...] = (
    "id",
    "supportsRoleHierarchy",
    "attributes",
    "reportExtendedMetadata",
    "reportTypeMetadata",
    "reportMetadata",
)

SUMMARY_PREFIX: dict[str, str] = {
    "s": "sum",
    "a": "average",
    "m": "min",
    "x": "max",
    "u": "unique",
}

_SUMMARY_TO_CODE: dict[str, str] = {
    "sum": "s",
    "average": "a",
    "avg": "a",
    "min": "m",
    "max": "x",
    "unique": "u",
}

_REPORT_ID_RE = re.compile(r"^00O[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?$")
_REPORT_ID_IN_URL_RE = re.compile(r"00O[A-Za-z0-9]{12}(?:[A-Za-z0-9]{3})?")
_DEVELOPER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
_AGGREGATE_PREFIX_RE = re.compile(r"^([samxu])!(.+)$")
_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_FORMULA_NAME_RE = {
    "summary": re.compile(r"^FORMULA\d+$"),
    "rowLevel": re.compile(r"^CDF\d+$"),
}


class ReportLookupError(SalesforceApiError):
    """Validation or lookup error raised by report helpers and tools."""

    def __init__(self, message: str, error_code: str):
        super().__init__(message, error_code=error_code)


@dataclass
class ReportWritePlan:
    action: Literal["create", "update"]
    report_id: str | None
    folder_name: str | None
    metadata: dict[str, Any]


# -- scalar & container helpers ----------------------------------------------


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _scalar_to_string(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and math.isfinite(value):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return (
                value.astimezone(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z")
            )
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return None


def _number_or_null(value: Any) -> int | float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        if re.fullmatch(r"[+-]?\d+", stripped):
            return int(stripped)
        if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?|[+-]?\d+[eE][+-]?\d+", stripped):
            parsed = float(stripped)
            if math.isfinite(parsed):
                return int(parsed) if parsed.is_integer() else parsed
    return None


def _bool_or_null(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _blank_to_none(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    return trimmed if trimmed else None


def _first_present(mapping: dict[str, Any], *keys: str) -> tuple[bool, Any]:
    for key in keys:
        if key in mapping:
            return True, mapping[key]
    return False, None


def _first_non_null(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        val = mapping.get(key)
        if val is not None:
            return val
    return None


def _first_str(mapping: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        val = _scalar_to_string(mapping.get(key))
        if val is not None:
            return val
    return None


def _require_list(value: Any, label: str, error_code: str) -> list[Any]:
    if not isinstance(value, list):
        raise ReportLookupError(f"{label} must be an array.", error_code)
    return value


def _date_only(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).strftime("%Y-%m-%d")
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.isoformat()
    text = _scalar_to_string(value)
    if not text:
        return None
    match = _DATE_PREFIX_RE.match(text)
    return match.group(1) if match else text


def _append_missing(values: list[Any], extras: list[str]) -> list[str]:
    result: list[str] = []
    for v in values:
        text = _scalar_to_string(v)
        result.append(text if text is not None else str(v))
    for extra in extras:
        if extra not in result:
            result.append(extra)
    return result


def _as_named_entries(value: Any, prefix: str = "FORMULA") -> list[tuple[str, dict[str, Any]]]:
    """Analytics describe returns formula collections as maps keyed by FORMULA1 / CDF1.
    Some payloads use arrays instead; accept both."""
    if isinstance(value, list):
        entries: list[tuple[str, dict[str, Any]]] = []
        for idx, item in enumerate(value):
            if not isinstance(item, dict):
                continue
            api_name = (
                _first_str(item, "developerName", "apiName", "api_name", "name")
                or f"{prefix}{idx + 1}"
            )
            entries.append((api_name, item))
        return entries
    if not isinstance(value, dict):
        return []
    return [(api_name, item) for api_name, item in value.items() if isinstance(item, dict)]


def _collect_type_metas(report_type_metadata: Any) -> list[dict[str, Any]]:
    if isinstance(report_type_metadata, list):
        return [item for item in report_type_metadata if isinstance(item, dict)]
    if not isinstance(report_type_metadata, dict):
        return []
    metas = [report_type_metadata]
    for block in _as_list(report_type_metadata.get("blocks")):
        if isinstance(block, dict):
            metas.append(block)
    return metas


# -- query & validation helpers ----------------------------------------------


def escape_soql_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def escape_soql_like(value: str) -> str:
    return escape_soql_string(value).replace("%", "\\%").replace("_", "\\_")


def normalize_report_format(fmt: str) -> str:
    mapped = REPORT_FORMATS.get(fmt.strip().lower())
    if not mapped:
        raise ReportLookupError(
            f'Unknown report format "{fmt}". Valid formats: Tabular, Summary, Matrix, MultiBlock.',
            "INVALID_FORMAT",
        )
    return mapped


def normalize_analytics_report_format(fmt: str) -> str:
    mapped = ANALYTICS_FORMATS.get(fmt.strip().lower())
    if not mapped:
        raise ReportLookupError(
            f'Unknown report format "{fmt}". Valid formats: TABULAR, SUMMARY, MATRIX, MULTI_BLOCK.',
            "INVALID_FORMAT",
        )
    return mapped


def resolve_list_limit(limit: Any = None) -> int:
    if limit is None:
        return 50
    if not _is_int(limit) or limit < 1:
        raise ReportLookupError("limit must be a positive integer.", "INVALID_LIMIT")
    if limit > 200:
        raise ReportLookupError("limit cannot exceed 200.", "INVALID_LIMIT")
    return limit


def resolve_report_sections(include: Any = None) -> list[str]:
    if include is None:
        return list(DEFAULT_REPORT_SECTIONS)
    if not isinstance(include, list):
        raise ReportLookupError("include must be an array of section names.", "INVALID_SECTION")
    if not include:
        return list(DEFAULT_REPORT_SECTIONS)
    allowed = set(REPORT_SECTIONS)
    mapped: list[str] = []
    unknown: list[str] = []
    for raw in include:
        section = _SECTION_ALIASES.get(raw, raw) if isinstance(raw, str) else str(raw)
        if section not in allowed:
            unknown.append(section)
        elif section not in mapped:
            mapped.append(section)
    if unknown:
        raise ReportLookupError(
            f"Unknown report section(s): {', '.join(unknown)}. "
            f"Valid sections: {', '.join(REPORT_SECTIONS)}.",
            "INVALID_SECTION",
        )
    return mapped


def extract_report_id(value: str) -> str:
    trimmed = value.strip()
    if _REPORT_ID_RE.fullmatch(trimmed):
        return trimmed
    if "/" in trimmed or ":" in trimmed:
        match = _REPORT_ID_IN_URL_RE.search(trimmed)
        if match:
            return match.group(0)
    return trimmed


def assert_report_id(value: str) -> None:
    if not _REPORT_ID_RE.fullmatch(value):
        raise ReportLookupError(
            "report_id must be a 15- or 18-character Salesforce report id (prefix 00O), "
            "or a report URL that contains one.",
            "INVALID_REPORT_ID",
        )


def normalize_describe_args(args: dict[str, Any] | None = None) -> dict[str, Any]:
    raw = args or {}
    report_id_raw = _blank_to_none(_first_non_null(raw, "report_id", "reportId"))
    namespace_raw = _first_non_null(raw, "namespace_prefix", "namespacePrefix")
    return {
        "report_id": extract_report_id(report_id_raw) if report_id_raw else None,
        "developer_name": _blank_to_none(_first_non_null(raw, "developer_name", "developerName")),
        "name": _blank_to_none(raw.get("name")),
        "folder_name": _blank_to_none(_first_non_null(raw, "folder_name", "folderName")),
        "namespace_prefix": namespace_raw.strip() if isinstance(namespace_raw, str) else None,
        "include": raw.get("include"),
    }


def build_report_list_query(args: dict[str, Any] | None = None) -> str:
    raw = args or {}
    limit = resolve_list_limit(raw.get("limit"))
    conditions: list[str] = []

    search = _blank_to_none(raw.get("search"))
    if search:
        term = escape_soql_like(search)
        conditions.append(f"(Name LIKE '%{term}%' OR DeveloperName LIKE '%{term}%')")

    folder_name = _blank_to_none(_first_non_null(raw, "folder_name", "folderName"))
    if folder_name:
        conditions.append(f"FolderName = '{escape_soql_string(folder_name)}'")

    fmt = _blank_to_none(raw.get("format"))
    if fmt:
        conditions.append(f"Format = '{escape_soql_string(normalize_report_format(fmt))}'")

    developer_name = _blank_to_none(_first_non_null(raw, "developer_name", "developerName"))
    if developer_name:
        conditions.append(f"DeveloperName = '{escape_soql_string(developer_name)}'")

    where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    return f"SELECT {', '.join(REPORT_LIST_FIELDS)} FROM Report{where} ORDER BY Name LIMIT {limit}"


def build_report_lookup_query(args: dict[str, Any]) -> str:
    normalized = normalize_describe_args(args)
    conditions: list[str] = []
    if normalized["report_id"]:
        conditions.append(f"Id = '{escape_soql_string(normalized['report_id'])}'")
    if normalized["developer_name"]:
        conditions.append(f"DeveloperName = '{escape_soql_string(normalized['developer_name'])}'")
    if normalized["name"]:
        conditions.append(f"Name = '{escape_soql_string(normalized['name'])}'")
    if not conditions:
        raise ReportLookupError(
            "Provide report_id, developer_name, or name to describe a report.",
            "MISSING_IDENTIFIER",
        )
    if normalized["folder_name"]:
        conditions.append(f"FolderName = '{escape_soql_string(normalized['folder_name'])}'")
    ns = normalized["namespace_prefix"]
    if isinstance(ns, str):
        conditions.append(
            f"NamespacePrefix = '{escape_soql_string(ns)}'" if ns else "NamespacePrefix = null"
        )
    return (
        f"SELECT {', '.join(REPORT_LIST_FIELDS)} FROM Report "
        f"WHERE {' AND '.join(conditions)} ORDER BY Name LIMIT 25"
    )


def build_report_folder_query(folder_name: str) -> str:
    escaped = escape_soql_string(folder_name.strip())
    return (
        "SELECT Id, Name, DeveloperName FROM Folder "
        f"WHERE Type = 'Report' AND (Name = '{escaped}' OR DeveloperName = '{escaped}') "
        "ORDER BY Name LIMIT 25"
    )


def map_report_summary(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _scalar_to_string(record.get("Id")),
        "name": _scalar_to_string(record.get("Name")),
        "developer_name": _scalar_to_string(record.get("DeveloperName")),
        "namespace_prefix": _scalar_to_string(record.get("NamespacePrefix")),
        "description": _scalar_to_string(record.get("Description")),
        "folder_name": _scalar_to_string(record.get("FolderName")),
        "format": _scalar_to_string(record.get("Format")),
        "last_run_date": _scalar_to_string(record.get("LastRunDate")),
        "last_modified_date": _scalar_to_string(record.get("LastModifiedDate")),
        "created_date": _scalar_to_string(record.get("CreatedDate")),
        "owner_id": _scalar_to_string(record.get("OwnerId")),
    }


# -- describe normalization --------------------------------------------------


class _ColumnLabelIndex:
    def __init__(self, extended: dict[str, Any]):
        self._maps = [
            m
            for key in (
                "detailColumnInfo",
                "groupingColumnInfo",
                "aggregateColumnInfo",
                "historicalColumnInfo",
            )
            if isinstance(m := extended.get(key), dict)
        ]

    def _read(self, api_name: str | None, field: str) -> str | None:
        if not api_name:
            return None
        for info_map in self._maps:
            info = info_map.get(api_name)
            if isinstance(info, dict):
                value = _scalar_to_string(info.get(field))
                if value:
                    return value
        return None

    def label(self, api_name: str | None) -> str | None:
        return self._read(api_name, "label")

    def data_type(self, api_name: str | None) -> str | None:
        return self._read(api_name, "dataType")


def _merge_extended(extended: dict[str, Any], block_id: str | None) -> dict[str, Any]:
    if not block_id:
        return extended
    blocks = extended.get("blocks")
    if isinstance(blocks, dict) and isinstance(blocks.get(block_id), dict):
        return {**extended, **blocks[block_id]}
    if isinstance(blocks, list):
        for block in blocks:
            if isinstance(block, dict) and (
                _scalar_to_string(block.get("blockId")) == block_id
                or _scalar_to_string(block.get("id")) == block_id
            ):
                return {**extended, **block}
    return extended


def _labeled_choice(type_meta: Any, info_key: str, value: str | None) -> str | None:
    if not value:
        return None
    for meta in _collect_type_metas(type_meta):
        info = meta.get(info_key)
        if not isinstance(info, dict):
            continue
        for choice in _as_list(info.get("values")):
            if not isinstance(choice, dict):
                continue
            choice_val = _first_str(choice, "value", "name")
            if choice_val == value:
                return _scalar_to_string(choice.get("label"))
    return None


def _date_duration_label(type_meta: Any, duration: str | None) -> str | None:
    if not duration:
        return None
    for meta in _collect_type_metas(type_meta):
        for group in _as_list(meta.get("standardDateFilterDurationGroups")):
            if not isinstance(group, dict):
                continue
            for item in _as_list(group.get("standardDateFilterDurations")):
                if isinstance(item, dict) and _scalar_to_string(item.get("value")) == duration:
                    return _scalar_to_string(item.get("label"))
    return None


def _standard_filter_labels(
    name: str, value: str | None, type_meta: Any
) -> tuple[str | None, str | None]:
    for meta in _collect_type_metas(type_meta):
        infos = meta.get("standardFilterInfos")
        if not isinstance(infos, dict):
            continue
        for key, info in infos.items():
            if not isinstance(info, dict):
                continue
            info_name = _scalar_to_string(info.get("name"))
            if key != name and info_name != name and not key.endswith(f".{name}"):
                continue
            value_label = None
            for choice in _as_list(info.get("filterValues")):
                if isinstance(choice, dict) and _scalar_to_string(choice.get("name")) == value:
                    value_label = _scalar_to_string(choice.get("label"))
                    break
            return _scalar_to_string(info.get("label")), value_label
    return None, None


def _normalize_field_filters(value: Any, index: _ColumnLabelIndex) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for position, flt in enumerate(_as_list(value), start=1):
        if not isinstance(flt, dict):
            result.append(
                {
                    "index": position,
                    "column": None,
                    "column_label": None,
                    "operator": None,
                    "value": None,
                    "filter_type": "fieldValue",
                    "is_run_page_editable": None,
                }
            )
            continue
        column = _scalar_to_string(flt.get("column"))
        result.append(
            {
                "index": position,
                "column": column,
                "column_label": index.label(column),
                "operator": _scalar_to_string(flt.get("operator")),
                "value": _scalar_to_string(flt.get("value")),
                "filter_type": _scalar_to_string(flt.get("filterType")) or "fieldValue",
                "is_run_page_editable": _bool_or_null(flt.get("isRunPageEditable")),
            }
        )
    return result


def _normalize_date_filter(
    value: Any, index: _ColumnLabelIndex, type_meta: Any
) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    column = _scalar_to_string(value.get("column"))
    duration = _scalar_to_string(value.get("durationValue"))
    start_date = _scalar_to_string(value.get("startDate"))
    end_date = _scalar_to_string(value.get("endDate"))
    if not column and not duration and not start_date and not end_date:
        return None
    return {
        "column": column,
        "column_label": index.label(column),
        "duration": duration,
        "duration_label": _date_duration_label(type_meta, duration),
        "start_date": start_date,
        "end_date": end_date,
    }


def _normalize_filters(
    metadata: dict[str, Any], index: _ColumnLabelIndex, type_meta: Any
) -> dict[str, Any]:
    logic = _scalar_to_string(metadata.get("reportBooleanFilter"))
    has_logic = bool(logic and logic.strip())
    scope = _scalar_to_string(metadata.get("scope"))
    division = _scalar_to_string(metadata.get("division"))

    standard_filters: list[dict[str, Any]] = []
    for item in _as_list(metadata.get("standardFilters")):
        if isinstance(item, str):
            standard_filters.append(
                {"name": item, "label": None, "value": None, "value_label": None}
            )
        elif not isinstance(item, dict):
            standard_filters.append(
                {"name": None, "label": None, "value": None, "value_label": None}
            )
        else:
            name = _scalar_to_string(item.get("name"))
            val = _scalar_to_string(item.get("value"))
            label, value_label = (
                _standard_filter_labels(name, val, type_meta) if name else (None, None)
            )
            standard_filters.append(
                {"name": name, "label": label, "value": val, "value_label": value_label}
            )

    cross_filters: list[dict[str, Any]] = []
    for cf in _as_list(metadata.get("crossFilters")):
        if not isinstance(cf, dict):
            continue
        primary_field = _scalar_to_string(cf.get("primaryEntityField"))
        cross_filters.append(
            {
                "related_entity": _scalar_to_string(cf.get("relatedEntity")),
                "primary_entity_field": primary_field,
                "primary_entity_field_label": index.label(primary_field),
                "related_entity_join_field": _scalar_to_string(cf.get("relatedEntityJoinField")),
                "includes_object": _bool_or_null(cf.get("includesObject")),
                "criteria": _normalize_field_filters(cf.get("criteria"), index),
            }
        )

    return {
        "combination": logic if has_logic else "AND",
        "explicit_logic": has_logic,
        "field_filters": _normalize_field_filters(metadata.get("reportFilters"), index),
        "standard_filters": standard_filters,
        "date_filter": _normalize_date_filter(metadata.get("standardDateFilter"), index, type_meta),
        "cross_filters": cross_filters,
        "division": division,
        "division_label": _labeled_choice(type_meta, "divisionInfo", division),
        "scope": scope,
        "scope_label": _labeled_choice(type_meta, "scopeInfo", scope),
        "role_hierarchy_filter_id": _scalar_to_string(metadata.get("userOrHierarchyFilterId")),
    }


def _normalize_formulas(metadata: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    summary = [
        {
            "api_name": api_name,
            "label": _first_str(val, "label", "masterLabel"),
            "description": _scalar_to_string(val.get("description")),
            "formula": _first_str(val, "formula", "calculatedFormula"),
            "formula_type": _first_str(val, "formulaType", "datatype", "dataType"),
            "decimal_places": _number_or_null(_first_non_null(val, "decimalPlaces", "scale")),
            "down_group": _scalar_to_string(val.get("downGroup")),
            "down_group_type": _first_str(val, "downGroupType", "downGroupingContext"),
            "across_group": _scalar_to_string(val.get("acrossGroup")),
            "across_group_type": _first_str(val, "acrossGroupType", "acrossGroupingContext"),
        }
        for api_name, val in _as_named_entries(metadata.get("customSummaryFormula"), "FORMULA")
    ]
    row_level = [
        {
            "api_name": api_name,
            "label": _scalar_to_string(val.get("label")),
            "description": _scalar_to_string(val.get("description")),
            "formula": _first_str(val, "formula", "calculatedFormula"),
            "formula_type": _first_str(val, "formulaType", "datatype", "dataType"),
            "decimal_places": _number_or_null(_first_non_null(val, "decimalPlaces", "scale")),
        }
        for api_name, val in _as_named_entries(metadata.get("customDetailFormula"), "CDF")
    ]
    return {"summary": summary, "row_level": row_level}


def _normalize_columns(
    names: Any, extended: dict[str, Any], info_key: str, index: _ColumnLabelIndex
) -> list[dict[str, Any]]:
    raw_map = extended.get(info_key)
    info_map = raw_map if isinstance(raw_map, dict) else {}
    columns: list[dict[str, Any]] = []
    for name in _as_list(names):
        api_name = _scalar_to_string(name)
        if api_name is None:
            api_name = str(name)
        info = info_map.get(api_name)
        info_dict = info if isinstance(info, dict) else {}
        columns.append(
            {
                "api_name": api_name,
                "label": _scalar_to_string(info_dict.get("label")) or index.label(api_name),
                "data_type": _scalar_to_string(info_dict.get("dataType"))
                or index.data_type(api_name),
            }
        )
    return columns


def _normalize_historical_columns(
    extended: dict[str, Any], index: _ColumnLabelIndex
) -> list[dict[str, Any]]:
    raw_map = extended.get("historicalColumnInfo")
    if not isinstance(raw_map, dict):
        return []
    columns: list[dict[str, Any]] = []
    for api_name, info in raw_map.items():
        if not isinstance(info, dict):
            continue
        columns.append(
            {
                "api_name": api_name,
                "label": _scalar_to_string(info.get("label")) or index.label(api_name),
                "data_type": _scalar_to_string(info.get("dataType")) or index.data_type(api_name),
            }
        )
    return columns


def _normalize_groupings(value: Any, index: _ColumnLabelIndex) -> list[dict[str, Any]]:
    groupings: list[dict[str, Any]] = []
    for grouping in _as_list(value):
        if not isinstance(grouping, dict):
            continue
        column = _first_str(grouping, "name", "field")
        groupings.append(
            {
                "column": column,
                "column_label": index.label(column),
                "data_type": index.data_type(column),
                "sort_order": _scalar_to_string(grouping.get("sortOrder")),
                "date_granularity": _scalar_to_string(grouping.get("dateGranularity")),
                "sort_aggregate": _scalar_to_string(grouping.get("sortAggregate")),
            }
        )
    return groupings


def _normalize_aggregates(
    metadata: dict[str, Any],
    extended: dict[str, Any],
    formulas: dict[str, list[dict[str, Any]]],
    index: _ColumnLabelIndex,
) -> list[dict[str, Any]]:
    raw_map = extended.get("aggregateColumnInfo")
    info_map = raw_map if isinstance(raw_map, dict) else {}
    formula_by_name = {f["api_name"]: f for f in formulas["summary"]}

    aggregates: list[dict[str, Any]] = []
    for item in _as_list(metadata.get("aggregates")):
        if isinstance(item, str):
            api_name = item
        elif isinstance(item, dict):
            api_name = _first_str(item, "column", "name") or ""
        else:
            api_name = _scalar_to_string(item) or ""

        info = info_map.get(api_name)
        info_dict = info if isinstance(info, dict) else {}
        label = _scalar_to_string(info_dict.get("label"))
        data_type = _scalar_to_string(info_dict.get("dataType"))

        if api_name == "RowCount":
            aggregates.append(
                {
                    "api_name": api_name,
                    "summary_type": "count",
                    "column": None,
                    "column_label": None,
                    "label": label if label is not None else "Record Count",
                    "data_type": data_type if data_type is not None else "int",
                    "formula": None,
                }
            )
            continue

        prefixed = _AGGREGATE_PREFIX_RE.match(api_name)
        if prefixed:
            column = prefixed.group(2)
            aggregates.append(
                {
                    "api_name": api_name,
                    "summary_type": SUMMARY_PREFIX.get(prefixed.group(1), "custom"),
                    "column": column,
                    "column_label": index.label(column),
                    "label": label,
                    "data_type": data_type,
                    "formula": None,
                }
            )
            continue

        formula = formula_by_name.get(api_name)
        aggregates.append(
            {
                "api_name": api_name,
                "summary_type": "customSummaryFormula" if formula else "custom",
                "column": None,
                "column_label": None,
                "label": label if label is not None else (formula["label"] if formula else None),
                "data_type": (
                    data_type
                    if data_type is not None
                    else (formula["formula_type"] if formula else None)
                ),
                "formula": formula["formula"] if formula else None,
            }
        )
    return aggregates


def _normalize_buckets(value: Any, index: _ColumnLabelIndex) -> list[dict[str, Any]]:
    buckets: list[dict[str, Any]] = []
    for bucket in _as_list(value):
        if not isinstance(bucket, dict):
            continue
        source_column = _first_str(bucket, "sourceColumnName", "sourceColumn")
        values: list[dict[str, Any]] = []
        for bv in _as_list(bucket.get("values")):
            if not isinstance(bv, dict):
                continue
            source_vals = [
                _scalar_to_string(s) if _scalar_to_string(s) is not None else str(s)
                for s in _as_list(bv.get("sourceDimensionValues"))
            ]
            values.append(
                {
                    "label": _scalar_to_string(bv.get("label")),
                    "source_values": source_vals,
                    "range_upper_bound": _number_or_null(bv.get("rangeUpperBound")),
                }
            )
        buckets.append(
            {
                # Analytics API payloads sometimes spell developerName as devloperName.
                "api_name": _first_str(bucket, "developerName", "devloperName"),
                "label": _scalar_to_string(bucket.get("label")),
                "bucket_type": _scalar_to_string(bucket.get("bucketType")),
                "source_column": source_column,
                "source_column_label": index.label(source_column),
                "null_treated_as_zero": _bool_or_null(bucket.get("nullTreatedAsZero")),
                "other_bucket_label": _scalar_to_string(bucket.get("otherBucketLabel")),
                "values": values,
            }
        )
    return buckets


def _normalize_charts(
    value: Any, aggregates: list[dict[str, Any]], index: _ColumnLabelIndex
) -> list[dict[str, Any]]:
    if value is None:
        return []
    agg_by_name = {a["api_name"]: a for a in aggregates}
    charts: list[dict[str, Any]] = []
    for chart in _as_list(value):
        if not isinstance(chart, dict):
            continue
        grouping = _first_str(chart, "groupings", "grouping")
        summaries: list[dict[str, Any]] = []
        for summary in _as_list(chart.get("summaries")):
            api_name = _scalar_to_string(summary)
            if api_name is None:
                api_name = str(summary)
            agg = agg_by_name.get(api_name)
            summaries.append(
                {
                    "api_name": api_name,
                    "label": (
                        agg["label"] if agg and agg["label"] is not None else index.label(api_name)
                    ),
                    "summary_type": agg["summary_type"] if agg else None,
                }
            )
        charts.append(
            {
                "chart_type": _scalar_to_string(chart.get("chartType")),
                "title": _scalar_to_string(chart.get("title")),
                "grouping": grouping,
                "grouping_label": index.label(grouping),
                "summaries": summaries,
                "has_legend": _bool_or_null(chart.get("hasLegend")),
                "show_chart_values": _bool_or_null(chart.get("showChartValues")),
                "summary_axis_location": _first_str(
                    chart, "summaryAxisLocation", "summaryAxisLocations"
                ),
            }
        )
    return charts


def _normalize_sorting(metadata: dict[str, Any], index: _ColumnLabelIndex) -> dict[str, Any]:
    raw_top = metadata.get("topRows")
    top_rows = (
        {
            "row_limit": _number_or_null(raw_top.get("rowLimit")),
            "direction": _scalar_to_string(raw_top.get("direction")),
        }
        if isinstance(raw_top, dict)
        else None
    )
    sort_by: list[dict[str, Any]] = []
    for sort in _as_list(metadata.get("sortBy")):
        if not isinstance(sort, dict):
            continue
        column = _first_str(sort, "sortColumn", "column")
        sort_by.append(
            {
                "column": column,
                "column_label": index.label(column),
                "sort_order": _scalar_to_string(sort.get("sortOrder")),
            }
        )
    return {"sort_by": sort_by, "top_rows": top_rows}


def _read_definition(
    metadata: dict[str, Any], extended: dict[str, Any], type_meta: Any
) -> dict[str, Any]:
    index = _ColumnLabelIndex(extended)
    formulas = _normalize_formulas(metadata)
    aggregates = _normalize_aggregates(metadata, extended, formulas, index)
    return {
        "filters": _normalize_filters(metadata, index, type_meta),
        "formulas": formulas,
        "columns": _normalize_columns(
            metadata.get("detailColumns"), extended, "detailColumnInfo", index
        ),
        "historical_columns": _normalize_historical_columns(extended, index),
        "groupings": {
            "down": _normalize_groupings(metadata.get("groupingsDown"), index),
            "across": _normalize_groupings(metadata.get("groupingsAcross"), index),
        },
        "aggregates": aggregates,
        "buckets": _normalize_buckets(metadata.get("buckets"), index),
        "charts": _normalize_charts(metadata.get("chart"), aggregates, index),
        "sorting": _normalize_sorting(metadata, index),
    }


def _pick_sections(full: dict[str, Any], sections: list[str]) -> dict[str, Any]:
    picked: dict[str, Any] = {}
    if "filters" in sections:
        picked["filters"] = full["filters"]
    if "formulas" in sections:
        picked["formulas"] = full["formulas"]
    if "columns" in sections:
        picked["columns"] = full["columns"]
        if full["historical_columns"]:
            picked["historical_columns"] = full["historical_columns"]
    if "groupings" in sections:
        picked["groupings"] = full["groupings"]
    if "aggregates" in sections:
        picked["aggregates"] = full["aggregates"]
    if "buckets" in sections:
        picked["buckets"] = full["buckets"]
    if "chart" in sections:
        picked["charts"] = full["charts"]
    if "sorting" in sections:
        picked["sorting"] = full["sorting"]
    return picked


def _has_chart_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, list):
        return any(isinstance(item, dict) for item in value)
    return isinstance(value, dict)


def _definition_parts(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    return [metadata, *(b for b in _as_list(metadata.get("blocks")) if isinstance(b, dict))]


def _summarize(metadata: dict[str, Any]) -> dict[str, Any]:
    parts = _definition_parts(metadata)
    formulas = [_normalize_formulas(part) for part in parts]
    return {
        "column_count": sum(len(_as_list(p.get("detailColumns"))) for p in parts),
        "grouping_down_count": sum(len(_as_list(p.get("groupingsDown"))) for p in parts),
        "grouping_across_count": sum(len(_as_list(p.get("groupingsAcross"))) for p in parts),
        "field_filter_count": sum(len(_as_list(p.get("reportFilters"))) for p in parts),
        "cross_filter_count": sum(len(_as_list(p.get("crossFilters"))) for p in parts),
        "standard_filter_count": sum(len(_as_list(p.get("standardFilters"))) for p in parts),
        "summary_formula_count": sum(len(f["summary"]) for f in formulas),
        "row_level_formula_count": sum(len(f["row_level"]) for f in formulas),
        "bucket_count": sum(len(_as_list(p.get("buckets"))) for p in parts),
        "aggregate_count": sum(len(_as_list(p.get("aggregates"))) for p in parts),
        "block_count": len(_as_list(metadata.get("blocks"))),
        "has_chart": any(_has_chart_value(p.get("chart")) for p in parts),
    }


def _report_type_of(value: Any) -> dict[str, str | None] | None:
    if not isinstance(value, dict):
        return None
    return {
        "label": _scalar_to_string(value.get("label")),
        "api_name": _first_str(value, "type", "apiName", "api_name"),
    }


def _normalize_identity(
    metadata: dict[str, Any],
    attributes: dict[str, Any],
    record: dict[str, Any] | None,
    type_meta: Any,
) -> dict[str, Any]:
    rec = record or {}
    scope = _scalar_to_string(metadata.get("scope"))
    snapshots = [
        d
        for item in _as_list(metadata.get("historicalSnapshotDates"))
        if (d := _scalar_to_string(item))
    ]
    return {
        "id": _scalar_to_string(metadata.get("id"))
        or _scalar_to_string(attributes.get("reportId"))
        or _scalar_to_string(rec.get("Id")),
        "name": _scalar_to_string(metadata.get("name"))
        or _scalar_to_string(attributes.get("reportName"))
        or _scalar_to_string(rec.get("Name")),
        "developer_name": _scalar_to_string(metadata.get("developerName"))
        or _scalar_to_string(rec.get("DeveloperName")),
        "namespace_prefix": _scalar_to_string(rec.get("NamespacePrefix")),
        "description": _scalar_to_string(metadata.get("description"))
        or _scalar_to_string(rec.get("Description")),
        "format": _scalar_to_string(metadata.get("reportFormat"))
        or _scalar_to_string(rec.get("Format")),
        "folder_id": _scalar_to_string(metadata.get("folderId")),
        "folder_name": _scalar_to_string(rec.get("FolderName")),
        "owner_id": _scalar_to_string(rec.get("OwnerId")),
        "report_type": _report_type_of(metadata.get("reportType"))
        or {"label": None, "api_name": None},
        "scope": scope,
        "scope_label": _labeled_choice(type_meta, "scopeInfo", scope),
        "currency": _scalar_to_string(metadata.get("currency")),
        "has_detail_rows": _bool_or_null(metadata.get("hasDetailRows")),
        "has_record_count": _bool_or_null(metadata.get("hasRecordCount")),
        "show_grand_total": _bool_or_null(metadata.get("showGrandTotal")),
        "show_subtotals": _bool_or_null(metadata.get("showSubtotals")),
        "supports_role_hierarchy": _bool_or_null(metadata.get("supportsRoleHierarchy")),
        "division": _scalar_to_string(metadata.get("division")),
        "last_run_date": _scalar_to_string(rec.get("LastRunDate")),
        "last_modified_date": _scalar_to_string(rec.get("LastModifiedDate")),
        "historical_snapshot_dates": snapshots,
    }


def _normalize_blocks(
    metadata: dict[str, Any],
    extended: dict[str, Any],
    type_meta: Any,
    sections: list[str],
) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for block in _as_list(metadata.get("blocks")):
        if not isinstance(block, dict):
            continue
        block_id = _first_str(block, "blockId", "id")
        full = _read_definition(block, _merge_extended(extended, block_id), type_meta)
        blocks.append(
            {
                "block_id": block_id,
                "name": _scalar_to_string(block.get("name")),
                "developer_name": _scalar_to_string(block.get("developerName")),
                "report_type": _report_type_of(block.get("reportType")),
                **_pick_sections(full, sections),
            }
        )
    return blocks


def _collect_available_fields(report_type_metadata: Any) -> dict[str, Any]:
    available_fields: list[dict[str, Any]] = []
    filter_operators: dict[str, list[dict[str, str]]] = {}

    for meta in _collect_type_metas(report_type_metadata):
        block_id = _scalar_to_string(meta.get("blockId"))
        report_type = _report_type_of(meta.get("reportType"))
        for category in _as_list(meta.get("categories")):
            if not isinstance(category, dict):
                continue
            category_label = _scalar_to_string(category.get("label"))
            columns = category.get("columns")
            entries: list[tuple[str, dict[str, Any]]] = []
            if isinstance(columns, list):
                for idx, col in enumerate(columns):
                    if not isinstance(col, dict):
                        continue
                    api_name = _first_str(col, "name", "apiName") or f"column_{idx}"
                    entries.append((api_name, col))
            elif isinstance(columns, dict):
                for api_name, col in columns.items():
                    if isinstance(col, dict):
                        entries.append((api_name, col))
            for api_name, col in entries:
                filter_values = [
                    {
                        "name": _scalar_to_string(choice.get("name")),
                        "label": _scalar_to_string(choice.get("label")),
                    }
                    for choice in _as_list(col.get("filterValues"))
                    if isinstance(choice, dict)
                ]
                field_entry: dict[str, Any] = {
                    "api_name": api_name,
                    "label": _scalar_to_string(col.get("label")),
                    "data_type": _scalar_to_string(col.get("dataType")),
                    "category": category_label,
                    "entity_column": _scalar_to_string(col.get("entityColumnName")),
                    "filterable": _bool_or_null(col.get("filterable")),
                    "field_to_field_filterable": _bool_or_null(col.get("fieldToFieldFilterable")),
                    "formula_eligible": _bool_or_null(col.get("allowedInCustomDetailFormula")),
                    "bucketable": _bool_or_null(col.get("bucketable")),
                    "is_custom": _bool_or_null(col.get("isCustom")),
                    "is_lookup": _bool_or_null(col.get("isLookup")),
                    "block_id": block_id,
                    "report_type": report_type,
                }
                if filter_values:
                    field_entry["filter_values"] = filter_values
                available_fields.append(field_entry)

        operator_map = meta.get("dataTypeFilterOperatorMap")
        if isinstance(operator_map, dict):
            for data_type, operators in operator_map.items():
                if data_type in filter_operators:
                    continue
                filter_operators[data_type] = [
                    {
                        "name": (op_name := _scalar_to_string(op.get("name")) or ""),
                        "label": _scalar_to_string(op.get("label")) or op_name,
                    }
                    for op in _as_list(operators)
                    if isinstance(op, dict)
                ]

    return {"available_fields": available_fields, "filter_operators": filter_operators}


def _has_describe_metadata(raw: Any) -> bool:
    if not isinstance(raw, dict):
        return False
    if isinstance(raw.get("reportMetadata"), dict):
        return True
    return any(key in raw for key in ("detailColumns", "reportFilters", "developerName"))


def _unwrap_describe(raw: Any) -> tuple[dict[str, Any], dict[str, Any], Any, dict[str, Any]]:
    if not isinstance(raw, dict):
        raise ReportLookupError("Report describe returned an empty response.", "INVALID_DESCRIBE")
    if isinstance(raw.get("reportMetadata"), dict):
        extended = raw.get("reportExtendedMetadata")
        attributes = raw.get("attributes")
        return (
            raw["reportMetadata"],
            extended if isinstance(extended, dict) else {},
            raw.get("reportTypeMetadata"),
            attributes if isinstance(attributes, dict) else {},
        )
    if any(key in raw for key in ("detailColumns", "reportFilters", "developerName")):
        return raw, {}, None, {}
    raise ReportLookupError(
        "Report describe response did not include report metadata.", "INVALID_DESCRIBE"
    )


def normalize_report_describe(
    raw: Any,
    record: dict[str, Any] | None = None,
    sections: list[str] | tuple[str, ...] | None = None,
) -> dict[str, Any]:
    resolved_sections = (
        list(DEFAULT_REPORT_SECTIONS)
        if sections is None
        else resolve_report_sections(list(sections))
    )
    metadata, extended, report_type, attributes = _unwrap_describe(raw)
    full = _read_definition(metadata, extended, report_type)
    picked = _pick_sections(full, resolved_sections)
    include_blocks = any(s in _STRUCTURAL_SECTIONS for s in resolved_sections)
    blocks = (
        _normalize_blocks(metadata, extended, report_type, resolved_sections)
        if include_blocks
        else []
    )
    available = (
        _collect_available_fields(report_type) if "available_fields" in resolved_sections else None
    )

    out: dict[str, Any] = {
        "report": _normalize_identity(metadata, attributes, record, report_type),
        "summary": _summarize(metadata),
        "sections": resolved_sections,
        **picked,
    }
    if blocks:
        out["blocks"] = blocks
    if available is not None:
        out.update(available)
    return out


# -- save / write-plan builders ----------------------------------------------


def _clean_raw_metadata(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError("report_metadata must be an object.", "INVALID_METADATA")
    nested = value.get("reportMetadata")
    if isinstance(nested, dict) and any(
        k in value for k in ("reportExtendedMetadata", "reportTypeMetadata", "attributes")
    ):
        source = nested
    else:
        source = value
    copy = dict(source)
    for key in METADATA_KEYS_TO_STRIP:
        copy.pop(key, None)
    return copy


def _validate_saved_identity(metadata: dict[str, Any]) -> None:
    name = _scalar_to_string(metadata.get("name"))
    if name is not None and len(name) > 40:
        raise ReportLookupError("Report name cannot exceed 40 characters.", "INVALID_NAME")
    developer_name = _scalar_to_string(metadata.get("developerName"))
    if developer_name is not None and not _DEVELOPER_NAME_RE.fullmatch(developer_name):
        raise ReportLookupError(
            "developer_name must start with a letter and contain only letters, numbers, "
            "and underscores, with at most 40 characters.",
            "INVALID_DEVELOPER_NAME",
        )
    description = metadata.get("description")
    if isinstance(description, str) and len(description) > 255:
        raise ReportLookupError(
            "Report description cannot exceed 255 characters.", "INVALID_DESCRIPTION"
        )


def _report_type_api_name(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        return _first_str(value, "type", "api_name", "apiName")
    return None


def _column_api_name(value: Any, label: str) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        api_name = _first_str(value, "api_name", "apiName", "column", "name")
        if api_name:
            return api_name
    raise ReportLookupError(f"Each {label} needs an api_name.", "INVALID_COLUMN")


def _to_field_filter(value: Any, position: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError(f"Field filter {position} must be an object.", "INVALID_FILTER")
    column = _scalar_to_string(value.get("column"))
    operator = _scalar_to_string(value.get("operator"))
    if not column or not operator:
        raise ReportLookupError(
            f"Field filter {position} needs a column and an operator.", "INVALID_FILTER"
        )
    if "value" not in value:
        raise ReportLookupError(f"Field filter {position} needs a value.", "INVALID_FILTER")
    raw_val = value["value"]
    flt: dict[str, Any] = {
        "column": column,
        "operator": operator,
        "value": "" if raw_val is None else (_scalar_to_string(raw_val) or ""),
    }
    filter_type = _first_str(value, "filter_type", "filterType")
    if filter_type:
        flt["filterType"] = filter_type
    editable = _first_non_null(value, "is_run_page_editable", "isRunPageEditable")
    if isinstance(editable, bool):
        flt["isRunPageEditable"] = editable
    return flt


def _to_date_filter(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError("date_filter must be an object.", "INVALID_FILTER")
    column = _scalar_to_string(value.get("column"))
    duration = _first_str(value, "duration", "durationValue", "duration_value")
    if not column or not duration:
        raise ReportLookupError("date_filter needs a column and a duration.", "INVALID_FILTER")
    return {
        "column": column,
        "durationValue": duration,
        "startDate": _date_only(_first_non_null(value, "start_date", "startDate")),
        "endDate": _date_only(_first_non_null(value, "end_date", "endDate")),
    }


def _to_cross_filter(value: Any, position: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError(f"Cross filter {position} must be an object.", "INVALID_FILTER")
    related_entity = _first_str(value, "related_entity", "relatedEntity")
    primary_field = _first_str(value, "primary_entity_field", "primaryEntityField")
    join_field = _first_str(value, "related_entity_join_field", "relatedEntityJoinField")
    includes_obj = _first_non_null(value, "includes_object", "includesObject")
    if (
        not related_entity
        or not primary_field
        or not join_field
        or not isinstance(includes_obj, bool)
    ):
        raise ReportLookupError(
            f"Cross filter {position} needs related_entity, primary_entity_field, "
            "related_entity_join_field, and includes_object.",
            "INVALID_FILTER",
        )
    raw_criteria = value.get("criteria")
    criteria = (
        []
        if raw_criteria is None
        else _require_list(raw_criteria, f"Cross filter {position} criteria", "INVALID_FILTER")
    )
    return {
        "relatedEntity": related_entity,
        "primaryEntityField": primary_field,
        "relatedEntityJoinField": join_field,
        "includesObject": includes_obj,
        "criteria": [_to_field_filter(c, idx) for idx, c in enumerate(criteria, start=1)],
    }


def _assign_filters(metadata: dict[str, Any], filters: Any) -> None:
    if not isinstance(filters, dict):
        raise ReportLookupError("filters must be an object.", "INVALID_FILTER")
    has_ff, ff_val = _first_present(filters, "field_filters", "fieldFilters")
    if has_ff:
        metadata["reportFilters"] = [
            _to_field_filter(f, idx)
            for idx, f in enumerate(
                _require_list(ff_val, "field_filters", "INVALID_FILTER"), start=1
            )
        ]
    if "combination" in filters:
        combination = _scalar_to_string(filters["combination"])
        metadata["reportBooleanFilter"] = (
            None if not combination or combination.strip().upper() == "AND" else combination.strip()
        )
    has_sf, sf_val = _first_present(filters, "standard_filters", "standardFilters")
    if has_sf:
        std_list: list[dict[str, str]] = []
        for idx, item in enumerate(
            _require_list(sf_val, "standard_filters", "INVALID_FILTER"), start=1
        ):
            if not isinstance(item, dict):
                raise ReportLookupError(
                    f"Standard filter {idx} must be an object.", "INVALID_FILTER"
                )
            name = _scalar_to_string(item.get("name"))
            if not name or "value" not in item:
                raise ReportLookupError(
                    f"Standard filter {idx} needs a name and a value.", "INVALID_FILTER"
                )
            raw_v = item["value"]
            std_list.append(
                {"name": name, "value": "" if raw_v is None else (_scalar_to_string(raw_v) or "")}
            )
        metadata["standardFilters"] = std_list
    has_df, df_val = _first_present(filters, "date_filter", "dateFilter")
    if has_df:
        metadata["standardDateFilter"] = None if df_val is None else _to_date_filter(df_val)
    has_cf, cf_val = _first_present(filters, "cross_filters", "crossFilters")
    if has_cf:
        metadata["crossFilters"] = [
            _to_cross_filter(cf, idx)
            for idx, cf in enumerate(
                _require_list(cf_val, "cross_filters", "INVALID_FILTER"), start=1
            )
        ]
    if "scope" in filters:
        metadata["scope"] = _scalar_to_string(filters["scope"])
    if "division" in filters:
        metadata["division"] = _scalar_to_string(filters["division"])
    has_rh, rh_val = _first_present(filters, "role_hierarchy_filter_id", "roleHierarchyFilterId")
    if has_rh:
        metadata["userOrHierarchyFilterId"] = _scalar_to_string(rh_val)


def _normalize_sort_order(value: Any) -> str | None:
    text = _scalar_to_string(value)
    if not text:
        return None
    lower = text.lower()
    if lower in ("asc", "ascending"):
        return "Asc"
    if lower in ("desc", "descending"):
        return "Desc"
    return text


def _to_grouping(value: Any, position: int, direction: Literal["down", "across"]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError(f"Grouping {position} must be an object.", "INVALID_GROUPING")
    name = _first_str(value, "column", "name", "field")
    if not name:
        raise ReportLookupError(f"Grouping {position} needs a column.", "INVALID_GROUPING")
    grouping: dict[str, Any] = {
        "name": name,
        "sortOrder": _normalize_sort_order(_first_non_null(value, "sort_order", "sortOrder"))
        or "Asc",
        "dateGranularity": _first_str(value, "date_granularity", "dateGranularity") or "None",
    }
    if direction == "down":
        has_sa, sa_val = _first_present(value, "sort_aggregate", "sortAggregate")
        if has_sa:
            grouping["sortAggregate"] = _scalar_to_string(sa_val)
    return grouping


def _aggregate_api_name(value: Any, position: int) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if not isinstance(value, dict):
        raise ReportLookupError(
            f"Aggregate {position} must be a string or an object.", "INVALID_AGGREGATE"
        )
    explicit = _first_str(value, "api_name", "apiName", "name")
    if explicit:
        return explicit
    summary_type = (_first_str(value, "summary_type", "summaryType") or "").lower()
    column = _scalar_to_string(value.get("column"))
    if summary_type in ("count", "rowcount"):
        return "RowCount"
    code = _SUMMARY_TO_CODE.get(summary_type)
    if not code:
        raise ReportLookupError(
            f"Aggregate {position} needs an api_name, or a summary_type and column.",
            "INVALID_AGGREGATE",
        )
    if not column:
        raise ReportLookupError(
            f"Aggregate {position} needs a column for summary type {summary_type}.",
            "INVALID_AGGREGATE",
        )
    return f"{code}!{column}"


def _decimal_places(value: Any, fallback: int | None) -> int | None:
    if value is None:
        return fallback
    parsed = _number_or_null(value)
    if parsed is None or not _is_int(parsed) or parsed < 0 or parsed > 18:
        raise ReportLookupError(
            "decimal_places must be a whole number from 0 through 18.", "INVALID_FORMULA"
        )
    return int(parsed)


def _formula_group_type(value: Any, fallback: str) -> str:
    text = _scalar_to_string(value)
    if not text:
        return fallback
    normalized = text.lower()
    if normalized not in FORMULA_GROUP_TYPES:
        raise ReportLookupError(
            "Formula group type must be all, custom, or grand_total.", "INVALID_FORMULA"
        )
    return normalized


def _to_formula_entry(
    value: Any, position: int, kind: Literal["summary", "rowLevel"]
) -> tuple[str, dict[str, Any]]:
    if not isinstance(value, dict):
        raise ReportLookupError(f"Formula {position} must be an object.", "INVALID_FORMULA")
    formula = _first_str(value, "formula", "calculatedFormula")
    label = _first_str(value, "label", "masterLabel")
    formula_type = (
        _first_str(value, "formula_type", "formulaType", "datatype", "dataType") or ""
    ).lower()
    if not formula or not label or not formula_type:
        raise ReportLookupError(
            f"Formula {position} needs a label, formula, and formula_type.", "INVALID_FORMULA"
        )
    allowed = SUMMARY_FORMULA_TYPES if kind == "summary" else ROW_FORMULA_TYPES
    if formula_type not in allowed:
        expected = (
            "number, currency, or percent"
            if kind == "summary"
            else "date, datetime, number, or text"
        )
        raise ReportLookupError(
            f"Formula {position} formula_type must be {expected}.", "INVALID_FORMULA"
        )
    prefix = "FORMULA" if kind == "summary" else "CDF"
    api_name = (
        _first_str(value, "api_name", "apiName", "developer_name", "developerName")
        or f"{prefix}{position}"
    )
    if not _FORMULA_NAME_RE[kind].fullmatch(api_name):
        label_kind = "Summary" if kind == "summary" else "Row-level"
        raise ReportLookupError(
            f'{label_kind} formula api_name must look like {prefix}1. Received "{api_name}".',
            "INVALID_FORMULA",
        )
    numeric = kind == "summary" or formula_type == "number"
    body: dict[str, Any] = {
        "label": label,
        "description": _scalar_to_string(value.get("description")),
        "formula": formula,
        "formulaType": formula_type,
        "decimalPlaces": (
            _decimal_places(_first_non_null(value, "decimal_places", "decimalPlaces", "scale"), 2)
            if numeric
            else None
        ),
    }
    if kind == "summary":
        body["downGroup"] = _first_str(value, "down_group", "downGroup")
        body["downGroupType"] = _formula_group_type(
            _first_non_null(value, "down_group_type", "downGroupType"), "all"
        )
        body["acrossGroup"] = _first_str(value, "across_group", "acrossGroup")
        body["acrossGroupType"] = _formula_group_type(
            _first_non_null(value, "across_group_type", "acrossGroupType"), "all"
        )
    return api_name, body


def _formula_map(entries: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for api_name, body in entries:
        if api_name in mapping:
            raise ReportLookupError(
                f"Formula api_name {api_name} is used more than once.", "INVALID_FORMULA"
            )
        mapping[api_name] = body
    return mapping


def _assign_formulas(metadata: dict[str, Any], formulas: Any) -> tuple[list[str], list[str]]:
    if formulas is None:
        return [], []
    if not isinstance(formulas, dict):
        raise ReportLookupError("formulas must be an object.", "INVALID_FORMULA")
    summary_names: list[str] = []
    row_names: list[str] = []
    if "summary" in formulas and formulas["summary"] is not None:
        entries = [
            _to_formula_entry(item, idx, "summary")
            for idx, item in enumerate(
                _require_list(formulas["summary"], "formulas.summary", "INVALID_FORMULA"),
                start=1,
            )
        ]
        metadata["customSummaryFormula"] = _formula_map(entries)
        summary_names = [api_name for api_name, _ in entries]
    has_rl, rl_val = _first_present(formulas, "row_level", "rowLevel")
    if has_rl and rl_val is not None:
        entries = [
            _to_formula_entry(item, idx, "rowLevel")
            for idx, item in enumerate(
                _require_list(rl_val, "formulas.row_level", "INVALID_FORMULA"),
                start=1,
            )
        ]
        metadata["customDetailFormula"] = _formula_map(entries)
        row_names = [api_name for api_name, _ in entries]
    return summary_names, row_names


def _to_bucket(value: Any, position: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError(f"Bucket {position} must be an object.", "INVALID_BUCKET")
    api_name = _first_str(
        value, "api_name", "apiName", "developer_name", "developerName", "devloperName"
    )
    source_column = _first_str(value, "source_column", "sourceColumn", "sourceColumnName")
    label = _scalar_to_string(value.get("label"))
    bucket_type = _first_str(value, "bucket_type", "bucketType")
    if not api_name or not source_column or not label or not bucket_type:
        raise ReportLookupError(
            f"Bucket {position} needs an api_name, label, bucket_type, and source_column.",
            "INVALID_BUCKET",
        )
    raw_values = value.get("values")
    bucket_values: list[dict[str, Any]] = []
    for idx, bv in enumerate(
        _require_list(
            [] if raw_values is None else raw_values,
            f"Bucket {position} values",
            "INVALID_BUCKET",
        ),
        start=1,
    ):
        if not isinstance(bv, dict):
            raise ReportLookupError(
                f"Bucket {position} value {idx} must be an object.", "INVALID_BUCKET"
            )
        has_sv, sv = _first_present(bv, "source_values", "sourceValues", "sourceDimensionValues")
        source_dimension_values = (
            []
            if not has_sv or sv is None
            else [
                _scalar_to_string(s) if _scalar_to_string(s) is not None else str(s)
                for s in _require_list(sv, f"Bucket {position} source values", "INVALID_BUCKET")
            ]
        )
        bucket_values.append(
            {
                "label": _scalar_to_string(bv.get("label")),
                "sourceDimensionValues": source_dimension_values,
                "rangeUpperBound": _number_or_null(
                    _first_non_null(bv, "range_upper_bound", "rangeUpperBound")
                ),
            }
        )
    null_as_zero = _first_non_null(value, "null_treated_as_zero", "nullTreatedAsZero")
    return {
        "developerName": api_name,
        "label": label,
        "bucketType": bucket_type,
        "sourceColumnName": source_column,
        "nullTreatedAsZero": null_as_zero is True,
        "otherBucketLabel": _first_str(value, "other_bucket_label", "otherBucketLabel"),
        "values": bucket_values,
    }


def _to_chart(value: Any, position: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ReportLookupError(f"Chart {position} must be an object.", "INVALID_CHART")
    chart_type = _first_str(value, "chart_type", "chartType")
    grouping = _first_str(value, "grouping", "groupings")
    if not chart_type or not grouping:
        raise ReportLookupError(
            f"Chart {position} needs a chart_type and a grouping.", "INVALID_CHART"
        )
    raw_summaries = value.get("summaries")
    summaries: list[str] = []
    for idx, summary in enumerate(
        _require_list(
            [] if raw_summaries is None else raw_summaries,
            f"Chart {position} summaries",
            "INVALID_CHART",
        ),
        start=1,
    ):
        if isinstance(summary, str) and summary.strip():
            summaries.append(summary.strip())
        elif isinstance(summary, dict) and (
            api_name := _first_str(summary, "api_name", "apiName", "name")
        ):
            summaries.append(api_name)
        else:
            raise ReportLookupError(
                f"Chart {position} summary {idx} needs an api_name.", "INVALID_CHART"
            )
    if not summaries:
        raise ReportLookupError(f"Chart {position} needs at least one summary.", "INVALID_CHART")
    has_legend = _first_non_null(value, "has_legend", "hasLegend")
    show_values = _first_non_null(value, "show_chart_values", "showChartValues")
    return {
        "chartType": chart_type,
        "title": _scalar_to_string(value.get("title")),
        "groupings": grouping,
        "summaries": summaries,
        "hasLegend": has_legend is True,
        "showChartValues": show_values is True,
        "summaryAxisLocations": _first_str(
            value, "summary_axis_location", "summaryAxisLocation", "summaryAxisLocations"
        )
        or "Y",
    }


def _assign_chart(metadata: dict[str, Any], value: Any) -> None:
    if value is None or (isinstance(value, list) and not value):
        metadata["chart"] = None
        return
    charts = value if isinstance(value, list) else [value]
    metadata["chart"] = [_to_chart(chart, idx) for idx, chart in enumerate(charts, start=1)]


def build_report_write_plan(args: dict[str, Any] | None = None) -> ReportWritePlan:
    """Build Analytics ``reportMetadata`` for a create or partial update.

    Omitted sections stay out of the payload so a PATCH leaves them unchanged.
    A provided section replaces that part of the report; an empty list clears it.
    """
    raw = args or {}
    report_id_input = _blank_to_none(_first_non_null(raw, "report_id", "reportId"))
    report_id = extract_report_id(report_id_input) if report_id_input else None
    if report_id is not None:
        assert_report_id(report_id)
    action: Literal["create", "update"] = "update" if report_id else "create"

    has_raw_meta, raw_meta = _first_present(raw, "report_metadata", "reportMetadata")
    metadata = _clean_raw_metadata(raw_meta) if has_raw_meta and raw_meta is not None else {}

    if "name" in raw:
        name = _blank_to_none(raw["name"])
        if not name:
            raise ReportLookupError("Report name cannot be empty.", "INVALID_NAME")
        metadata["name"] = name

    developer_name = _blank_to_none(_first_non_null(raw, "developer_name", "developerName"))
    if developer_name:
        metadata["developerName"] = developer_name

    if "description" in raw:
        metadata["description"] = _scalar_to_string(raw["description"])

    folder_id = _blank_to_none(_first_non_null(raw, "folder_id", "folderId"))
    if folder_id:
        metadata["folderId"] = folder_id

    report_type = _report_type_api_name(_first_non_null(raw, "report_type", "reportType"))
    if report_type:
        metadata["reportType"] = {"type": report_type}

    report_format = _blank_to_none(_first_non_null(raw, "report_format", "reportFormat"))
    if report_format:
        metadata["reportFormat"] = normalize_analytics_report_format(report_format)

    if "columns" in raw and raw["columns"] is not None:
        metadata["detailColumns"] = [
            _column_api_name(col, "column")
            for col in _require_list(raw["columns"], "columns", "INVALID_COLUMN")
        ]

    if "groupings" in raw and raw["groupings"] is not None:
        groupings = raw["groupings"]
        if not isinstance(groupings, dict):
            raise ReportLookupError("groupings must be an object.", "INVALID_GROUPING")
        if "down" in groupings and groupings["down"] is not None:
            metadata["groupingsDown"] = [
                _to_grouping(g, idx, "down")
                for idx, g in enumerate(
                    _require_list(groupings["down"], "groupings.down", "INVALID_GROUPING"),
                    start=1,
                )
            ]
        if "across" in groupings and groupings["across"] is not None:
            metadata["groupingsAcross"] = [
                _to_grouping(g, idx, "across")
                for idx, g in enumerate(
                    _require_list(groupings["across"], "groupings.across", "INVALID_GROUPING"),
                    start=1,
                )
            ]

    if "aggregates" in raw and raw["aggregates"] is not None:
        metadata["aggregates"] = [
            _aggregate_api_name(agg, idx)
            for idx, agg in enumerate(
                _require_list(raw["aggregates"], "aggregates", "INVALID_AGGREGATE"), start=1
            )
        ]

    filters = raw.get("filters")
    filters_dict = filters if isinstance(filters, dict) else {}
    if "scope" in raw and "scope" not in filters_dict:
        metadata["scope"] = _scalar_to_string(raw["scope"])
    if "division" in raw and "division" not in filters_dict:
        metadata["division"] = _scalar_to_string(raw["division"])
    if "filters" in raw and filters is not None:
        _assign_filters(metadata, filters)

    summary_names, row_names = _assign_formulas(metadata, raw.get("formulas"))

    if "buckets" in raw and raw["buckets"] is not None:
        metadata["buckets"] = [
            _to_bucket(b, idx)
            for idx, b in enumerate(
                _require_list(raw["buckets"], "buckets", "INVALID_BUCKET"), start=1
            )
        ]

    if "chart" in raw:
        _assign_chart(metadata, raw["chart"])
    elif "charts" in raw:
        _assign_chart(metadata, raw["charts"])

    if "sorting" in raw and raw["sorting"] is not None:
        sorting = raw["sorting"]
        if not isinstance(sorting, dict):
            raise ReportLookupError("sorting must be an object.", "INVALID_SORT")
        has_sb, sb_val = _first_present(sorting, "sort_by", "sortBy")
        if has_sb:
            sort_entries: list[dict[str, str]] = []
            for idx, item in enumerate(
                _require_list(sb_val, "sorting.sort_by", "INVALID_SORT"), start=1
            ):
                if not isinstance(item, dict):
                    raise ReportLookupError(f"Sort {idx} must be an object.", "INVALID_SORT")
                col = _first_str(item, "column", "sortColumn")
                if not col:
                    raise ReportLookupError(f"Sort {idx} needs a column.", "INVALID_SORT")
                sort_entries.append(
                    {
                        "sortColumn": col,
                        "sortOrder": _normalize_sort_order(
                            _first_non_null(item, "sort_order", "sortOrder")
                        )
                        or "Asc",
                    }
                )
            metadata["sortBy"] = sort_entries
        has_tr, tr_val = _first_present(sorting, "top_rows", "topRows")
        if has_tr:
            if tr_val is None:
                metadata["topRows"] = None
            elif isinstance(tr_val, dict):
                row_limit = _number_or_null(_first_non_null(tr_val, "row_limit", "rowLimit"))
                if row_limit is None or not _is_int(row_limit) or row_limit < 1:
                    raise ReportLookupError(
                        "sorting.top_rows.row_limit must be a positive integer.", "INVALID_SORT"
                    )
                metadata["topRows"] = {
                    "rowLimit": int(row_limit),
                    "direction": _scalar_to_string(tr_val.get("direction")) or "Desc",
                }
            else:
                raise ReportLookupError(
                    "sorting.top_rows must be an object or null.", "INVALID_SORT"
                )

    for snake_key, camel_key in (
        ("has_detail_rows", "hasDetailRows"),
        ("has_record_count", "hasRecordCount"),
        ("show_grand_total", "showGrandTotal"),
        ("show_subtotals", "showSubtotals"),
    ):
        val = _first_non_null(raw, snake_key, camel_key)
        if isinstance(val, bool):
            metadata[camel_key] = val

    if "currency" in raw:
        metadata["currency"] = _scalar_to_string(raw["currency"])

    if row_names and isinstance(metadata.get("detailColumns"), list):
        metadata["detailColumns"] = _append_missing(metadata["detailColumns"], row_names)
    elif action == "create" and row_names and not isinstance(metadata.get("detailColumns"), list):
        metadata["detailColumns"] = list(row_names)

    if summary_names and isinstance(metadata.get("aggregates"), list):
        metadata["aggregates"] = _append_missing(metadata["aggregates"], summary_names)
    elif action == "create" and summary_names and not isinstance(metadata.get("aggregates"), list):
        metadata["aggregates"] = list(summary_names)

    if not _scalar_to_string(metadata.get("reportFormat")):
        across_count = (
            len(metadata["groupingsAcross"])
            if isinstance(metadata.get("groupingsAcross"), list)
            else 0
        )
        down_count = (
            len(metadata["groupingsDown"]) if isinstance(metadata.get("groupingsDown"), list) else 0
        )
        if across_count > 0:
            metadata["reportFormat"] = "MATRIX"
        elif down_count > 0:
            metadata["reportFormat"] = "SUMMARY"

    _validate_saved_identity(metadata)

    folder_name = (
        None if folder_id else _blank_to_none(_first_non_null(raw, "folder_name", "folderName"))
    )
    if action == "create":
        if not _scalar_to_string(metadata.get("name")):
            raise ReportLookupError(
                "Creating a report requires a name. Pass report_id to edit an existing report.",
                "MISSING_NAME",
            )
        rt = metadata.get("reportType")
        created_type = _scalar_to_string(rt.get("type")) if isinstance(rt, dict) else None
        if not created_type:
            raise ReportLookupError(
                "Creating a report requires report_type, such as Opportunity or AccountList.",
                "MISSING_REPORT_TYPE",
            )
    elif not metadata and not folder_name:
        raise ReportLookupError(
            "Provide at least one change to edit the report.", "MISSING_CHANGES"
        )

    return ReportWritePlan(
        action=action, report_id=report_id, folder_name=folder_name, metadata=metadata
    )


def _criteria_text(args: dict[str, Any]) -> str:
    parts: list[str] = []
    if args.get("report_id"):
        parts.append(f"report_id={args['report_id']}")
    if args.get("developer_name"):
        parts.append(f"developer_name={args['developer_name']}")
    if args.get("name"):
        parts.append(f"name={args['name']}")
    if args.get("folder_name"):
        parts.append(f"folder_name={args['folder_name']}")
    ns = args.get("namespace_prefix")
    if isinstance(ns, str):
        parts.append(f"namespace_prefix={ns or '(none)'}")
    return ", ".join(parts)


def _resolve_folder_id(client: SalesforceClient, folder_name: str) -> str:
    result = client.query(build_report_folder_query(folder_name))
    records = [r for r in result.get("records") or [] if isinstance(r, dict)]
    exact = [
        r for r in records if r.get("Name") == folder_name or r.get("DeveloperName") == folder_name
    ]
    matches = exact if exact else records
    if not matches:
        raise ReportLookupError(
            f'No report folder matched "{folder_name}". Private reports use the user id as '
            "folder_id, and unfiled public reports use the org id.",
            "NOT_FOUND",
        )
    if len(matches) > 1:
        listed = [
            {
                "id": _scalar_to_string(r.get("Id")),
                "name": _scalar_to_string(r.get("Name")),
                "developer_name": _scalar_to_string(r.get("DeveloperName")),
            }
            for r in matches
        ]
        raise ReportLookupError(
            f'Multiple report folders matched "{folder_name}". '
            f"Pass folder_id for one of them: {to_compact_json(listed)}",
            "MULTIPLE_MATCHES",
        )
    folder_id = _scalar_to_string(matches[0].get("Id"))
    if not folder_id:
        raise ReportLookupError(
            f'The report folder "{folder_name}" did not include an Id.', "NOT_FOUND"
        )
    return folder_id


# -- MCP tool definitions & handlers -----------------------------------------

LIST_REPORTS = Tool(
    name="list_reports",
    description=(
        "List saved Salesforce reports visible to the current user. Filter by a "
        "search string (name or developer name), exact developer_name, folder label, "
        "or format (Tabular, Summary, Matrix, or MultiBlock). Returns report ids "
        "and summary fields for describe_report. Omitting filters returns the first "
        "50 reports ordered by name."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "search": {
                "type": "string",
                "description": "Substring matched against report name and developer name.",
            },
            "developer_name": {
                "type": "string",
                "description": "Exact report developer name (API name).",
            },
            "folder_name": {
                "type": "string",
                "description": (
                    "Exact report folder label, such as Public Reports or a custom folder name."
                ),
            },
            "format": {
                "type": "string",
                "description": (
                    "Report format: Tabular, Summary, Matrix, or MultiBlock (joined reports)."
                ),
            },
            "limit": {
                "type": "integer",
                "description": "Maximum reports to return (default 50, maximum 200).",
            },
        },
    },
    annotations=ToolAnnotations(
        title="List reports",
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    ),
)


def handle_list_reports(client: SalesforceClient, arguments: dict) -> str:
    limit = resolve_list_limit(arguments.get("limit"))
    raw_fmt = _blank_to_none(arguments.get("format"))
    fmt = normalize_report_format(raw_fmt) if raw_fmt else None
    soql = build_report_list_query({**arguments, "format": fmt, "limit": limit})
    result = client.query(soql)
    reports = [map_report_summary(r) for r in result.get("records") or [] if isinstance(r, dict)]
    return to_compact_json(
        {
            "count": len(reports),
            "limit": limit,
            "criteria": {
                "search": _blank_to_none(arguments.get("search")),
                "folder_name": _blank_to_none(
                    _first_non_null(arguments, "folder_name", "folderName")
                ),
                "format": fmt,
                "developer_name": _blank_to_none(
                    _first_non_null(arguments, "developer_name", "developerName")
                ),
            },
            "reports": reports,
        }
    )


DESCRIBE_REPORT = Tool(
    name="describe_report",
    description=(
        "Inspect a saved Salesforce report definition without running it. Returns "
        "filters (field filters, boolean filter logic, standard filters, date filter, "
        "cross filters, scope, division, and role hierarchy), formulas (custom summary "
        "and row-level formulas, including the expression), columns, groupings, "
        "aggregates, buckets, charts, and sorting. Joined reports include each block "
        "with its own filters and formulas. Identify the report with report_id, "
        "developer_name, or name. folder_name and namespace_prefix disambiguate "
        "shared names. Pass include to limit sections; add available_fields to list "
        "report-type fields and which ones are filterable or allowed in row-level formulas."
    ),
    inputSchema={
        "type": "object",
        "properties": {
            "report_id": {
                "type": "string",
                "description": (
                    "Salesforce report id (00O...) or a Lightning report URL containing that id."
                ),
            },
            "developer_name": {
                "type": "string",
                "description": "Exact report developer name (API name).",
            },
            "name": {
                "type": "string",
                "description": "Exact report display name.",
            },
            "folder_name": {
                "type": "string",
                "description": (
                    "Exact folder label, used when name or developer_name matches more than "
                    "one report."
                ),
            },
            "namespace_prefix": {
                "type": "string",
                "description": (
                    "Package namespace. Pass an empty string for reports with no namespace."
                ),
            },
            "include": {
                "type": "array",
                "items": {"type": "string", "enum": list(REPORT_SECTIONS)},
                "description": (
                    "Sections to return. Defaults to filters, formulas, columns, groupings, "
                    "aggregates, buckets, chart, and sorting. The chart section is returned "
                    "as charts. available_fields can be large."
                ),
            },
        },
    },
    annotations=ToolAnnotations(
        title="Describe report",
        readOnlyHint=True,
        idempotentHint=True,
        openWorldHint=False,
    ),
)


def handle_describe_report(client: SalesforceClient, arguments: dict) -> str:
    normalized = normalize_describe_args(arguments)
    sections = resolve_report_sections(normalized["include"])
    if normalized["report_id"]:
        assert_report_id(normalized["report_id"])
    soql = build_report_lookup_query(normalized)
    found = client.query(soql)
    records = [r for r in found.get("records") or [] if isinstance(r, dict)]
    if not records:
        raise ReportLookupError(f"No report matched {_criteria_text(normalized)}.", "NOT_FOUND")
    if len(records) > 1:
        matches = [map_report_summary(r) for r in records]
        truncated = " (showing 25)" if len(records) == 25 else ""
        raise ReportLookupError(
            f"Multiple reports matched{truncated}. Pass report_id to describe one of them: "
            f"{to_compact_json(matches)}",
            "MULTIPLE_MATCHES",
        )
    record = records[0]
    report_id = _scalar_to_string(record.get("Id"))
    if not report_id:
        raise ReportLookupError("The matched report did not include an Id.", "NOT_FOUND")
    described = client.describe_report(report_id)
    return to_compact_json(normalize_report_describe(described, record, sections))


SAVE_REPORT = Tool(
    name="save_report",
    description=(
        "Create or edit a saved Salesforce report definition. Requires confirm=true: "
        "first present the exact report creation or edits to the user and get their "
        "approval. Pass report_id (or a Lightning report URL) to edit an existing "
        "report. Omit report_id to create one; name and report_type are required "
        "(e.g. Opportunity or AccountList). Only the parts you send are changed: "
        "filters, formulas, columns, groupings, aggregates, buckets, chart, and "
        "sorting each replace that part of the report; omit a part to leave it "
        "unchanged, and pass an empty array to clear it. filters.combination 'AND' "
        "clears custom filter logic. Summary formulas use api_name like FORMULA1 and "
        "row-level formulas use CDF1; those names are added to aggregates or columns "
        "when you send those lists, and on create even if omitted. Copy column and "
        "report_type api_name from describe_report. folder_id is a folder id, a user "
        "id for a private report, or the org id for unfiled public reports; "
        "folder_name selects a folder by its label. report_metadata is raw Analytics "
        "metadata applied before the structured fields (use it for joined-report blocks)."
    ),
    inputSchema={
        "type": "object",
        "required": ["confirm"],
        "properties": {
            "report_id": {
                "type": "string",
                "description": (
                    "Report id (00O...) or Lightning report URL. Required when editing. "
                    "Omit to create."
                ),
            },
            "name": {
                "type": "string",
                "description": "Report display name, up to 40 characters. Required when creating.",
            },
            "developer_name": {
                "type": "string",
                "description": (
                    "Report API name. Letters, numbers, and underscores, starting with a "
                    "letter, up to 40 characters."
                ),
            },
            "description": {
                "type": ["string", "null"],
                "description": "Report description, up to 255 characters. Pass null to clear it.",
            },
            "folder_id": {
                "type": "string",
                "description": (
                    "Folder id. Use the running user id for a private report, or the org id "
                    "for unfiled public reports."
                ),
            },
            "folder_name": {
                "type": "string",
                "description": (
                    "Report folder label or developer name. Used when folder_id is omitted."
                ),
            },
            "report_type": {
                "type": "string",
                "description": (
                    "Report type API name, such as Opportunity or AccountList. Required when "
                    "creating. Copy report_type.api_name from describe_report."
                ),
            },
            "report_format": {
                "type": "string",
                "description": (
                    "TABULAR, SUMMARY, MATRIX, or MULTI_BLOCK. Groupings make a new report "
                    "SUMMARY, or MATRIX when an across grouping is set."
                ),
            },
            "columns": {
                "type": "array",
                "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
                "description": (
                    "Detail column API names in order, or column objects with api_name from "
                    "describe_report. Replaces the report columns. Include CDF1 to show a "
                    "row-level formula."
                ),
            },
            "groupings": {
                "type": "object",
                "description": (
                    "Row and column groupings. down and across replace those groupings. Each "
                    "item needs column. sort_order defaults to Asc and date_granularity "
                    "defaults to None."
                ),
                "properties": {
                    "down": {"type": "array", "items": {"type": "object"}},
                    "across": {"type": "array", "items": {"type": "object"}},
                },
            },
            "aggregates": {
                "type": "array",
                "items": {"anyOf": [{"type": "string"}, {"type": "object"}]},
                "description": (
                    "Aggregate API names such as RowCount, s!AMOUNT, a!AMOUNT, m!AMOUNT, "
                    "x!AMOUNT, u!ACCOUNT_NAME, or FORMULA1. An object with api_name, or "
                    "summary_type and column, is also accepted."
                ),
            },
            "filters": {
                "type": "object",
                "description": (
                    "Filter parts to replace. combination is the boolean logic, or AND to "
                    "clear it. field_filters use column, operator, and value. Operators "
                    "include equals, notEqual, lessThan, greaterThan, lessOrEqual, "
                    "greaterOrEqual, contains, notContain, startsWith, includes, excludes, "
                    "and within. filter_type is fieldValue or fieldToField. date_filter uses "
                    "column and duration. Pass null for date_filter, scope, division, or "
                    "role_hierarchy_filter_id to clear that filter."
                ),
                "properties": {
                    "combination": {"type": ["string", "null"]},
                    "field_filters": {"type": "array", "items": {"type": "object"}},
                    "standard_filters": {"type": "array", "items": {"type": "object"}},
                    "date_filter": {"type": ["object", "null"]},
                    "cross_filters": {"type": "array", "items": {"type": "object"}},
                    "scope": {"type": ["string", "null"]},
                    "division": {"type": ["string", "null"]},
                    "role_hierarchy_filter_id": {"type": ["string", "null"]},
                },
            },
            "scope": {
                "type": ["string", "null"],
                "description": "Report scope, such as organization. filters.scope overrides this.",
            },
            "division": {
                "type": ["string", "null"],
                "description": "Division filter value. filters.division overrides this.",
            },
            "formulas": {
                "type": "object",
                "description": (
                    "Replaces summary formulas, row-level formulas, or both. Each formula "
                    "needs label, formula, and formula_type. Summary formula_type is number, "
                    "currency, or percent. Row-level formula_type is date, datetime, number, "
                    "or text. decimal_places defaults to 2 for numeric formulas. api_name "
                    "defaults to FORMULA1 or CDF1."
                ),
                "properties": {
                    "summary": {"type": "array", "items": {"type": "object"}},
                    "row_level": {"type": "array", "items": {"type": "object"}},
                },
            },
            "buckets": {
                "type": "array",
                "items": {"type": "object"},
                "description": (
                    "Bucket fields. Each needs api_name, label, bucket_type, and "
                    "source_column. Replaces every bucket."
                ),
            },
            "chart": {
                "type": ["object", "null"],
                "description": (
                    "Chart to save, or null to remove it. Needs chart_type, grouping, and "
                    "summaries."
                ),
            },
            "sorting": {
                "type": "object",
                "description": (
                    "sort_by replaces the sort. top_rows sets a row limit, or null clears it."
                ),
                "properties": {
                    "sort_by": {"type": "array", "items": {"type": "object"}},
                    "top_rows": {"type": ["object", "null"]},
                },
            },
            "has_detail_rows": {"type": "boolean", "description": "Include detail rows."},
            "has_record_count": {"type": "boolean", "description": "Show the record count."},
            "show_grand_total": {"type": "boolean"},
            "show_subtotals": {"type": "boolean"},
            "currency": {
                "type": ["string", "null"],
                "description": "Report currency, such as USD. Pass null to clear it.",
            },
            "report_metadata": {
                "type": "object",
                "description": (
                    "Raw Analytics reportMetadata. Applied first. Structured fields override "
                    "the same parts. id and other read-only keys are removed."
                ),
            },
            "confirm": {
                "type": "boolean",
                "description": (
                    "Must be literally true. Before setting it, show the user whether this "
                    "creates or edits a report, the target report/folder, and every definition "
                    "change, and get their approval."
                ),
            },
        },
    },
    annotations=ToolAnnotations(
        title="Save report",
        readOnlyHint=False,
        destructiveHint=True,
        idempotentHint=False,
        openWorldHint=False,
    ),
)


def handle_save_report(client: SalesforceClient, arguments: dict) -> str:
    plan = build_report_write_plan(arguments)
    folder_note = f" in folder {plan.folder_name!r}" if plan.folder_name else ""
    if plan.action == "create":
        action_desc = (
            f"create Salesforce report {plan.metadata.get('name')!r}{folder_note} "
            f"with metadata {to_compact_json(plan.metadata)}"
        )
    else:
        action_desc = (
            f"update Salesforce report {plan.report_id}{folder_note} "
            f"with metadata {to_compact_json(plan.metadata)}"
        )
    gate = check_confirm(
        arguments,
        action_desc,
        present=(
            "whether this creates or edits a report, the target report/folder, and every change"
        ),
    )
    if gate:
        return gate

    if plan.folder_name:
        plan.metadata["folderId"] = _resolve_folder_id(client, plan.folder_name)

    if plan.action == "update":
        assert plan.report_id is not None
        saved = client.update_report(plan.report_id, plan.metadata)
        verb = "updated"
    else:
        saved = client.create_report(plan.metadata)
        verb = "created"

    if _has_describe_metadata(saved):
        payload: dict[str, Any] = {**normalize_report_describe(saved), "action": verb}
    else:
        payload = {"action": verb, "saved": saved}
    return to_compact_json(payload)


TOOLS = [
    (LIST_REPORTS, handle_list_reports),
    (DESCRIBE_REPORT, handle_describe_report),
    (SAVE_REPORT, handle_save_report),
]
