import json
from datetime import datetime, timezone

import pytest
from conftest import json_response

from simple_salesforce_mcp.server import dispatch_tool
from simple_salesforce_mcp.sf_client import SalesforceApiError
from simple_salesforce_mcp.tools.reports import (
    ReportLookupError,
    assert_report_id,
    build_report_folder_query,
    build_report_list_query,
    build_report_lookup_query,
    build_report_write_plan,
    extract_report_id,
    handle_describe_report,
    handle_list_reports,
    handle_save_report,
    map_report_summary,
    normalize_report_describe,
    normalize_report_format,
    resolve_report_sections,
)

PIPELINE_DESCRIBE = {
    "attributes": {
        "reportId": "00O000000000001AAA",
        "reportName": "Pipeline",
    },
    "reportExtendedMetadata": {
        "detailColumnInfo": {
            "AMOUNT": {"label": "Amount", "dataType": "currency"},
            "TYPE": {"label": "Type", "dataType": "picklist"},
            "CLOSE_DATE": {"label": "Close Date", "dataType": "date"},
            "ACCOUNT_NAME": {"label": "Account Name", "dataType": "string"},
            "CDF1": {"label": "Ten Percent", "dataType": "double"},
        },
        "groupingColumnInfo": {
            "STAGE_NAME": {"label": "Stage", "dataType": "picklist"},
            "CLOSE_DATE": {"label": "Close Date", "dataType": "date"},
        },
        "aggregateColumnInfo": {
            "s!AMOUNT": {"label": "Sum of Amount", "dataType": "currency"},
            "RowCount": {"label": "Record Count", "dataType": "int"},
            "FORMULA1": {"label": "Average Amount", "dataType": "double"},
            "u!ACCOUNT_NAME": {"label": "Unique Account Names", "dataType": "int"},
        },
        "historicalColumnInfo": {
            "AMOUNT__hst": {"label": "Amount (Historical)", "dataType": "currency"},
        },
    },
    "reportTypeMetadata": {
        "categories": [
            {
                "label": "Opportunity",
                "columns": {
                    "AMOUNT": {
                        "label": "Amount",
                        "dataType": "currency",
                        "filterable": True,
                        "allowedInCustomDetailFormula": True,
                        "bucketable": True,
                        "isCustom": False,
                        "isLookup": False,
                        "entityColumnName": "Opportunity.Amount",
                        "fieldToFieldFilterable": True,
                        "filterValues": [],
                    }
                },
            }
        ],
        "dataTypeFilterOperatorMap": {
            "currency": [{"name": "greaterThan", "label": "greater than"}],
        },
        "standardFilterInfos": {
            "Opportunity.open": {
                "label": "Opportunity Status",
                "filterValues": [
                    {"name": "all", "label": "All"},
                    {"name": "open", "label": "Open"},
                ],
            },
            "probability": {
                "label": "Probability",
                "filterValues": [{"name": "gt90", "label": "> 90%"}],
            },
        },
        "scopeInfo": {
            "values": [{"value": "organization", "label": "All opportunities"}],
        },
        "divisionInfo": {
            "values": [{"value": "West", "label": "West Coast"}],
        },
        "standardDateFilterDurationGroups": [
            {
                "label": "Fiscal Year",
                "standardDateFilterDurations": [
                    {"value": "THIS_FISCAL_YEAR", "label": "Current FY"}
                ],
            }
        ],
    },
    "reportMetadata": {
        "id": "00O000000000001AAA",
        "name": "Pipeline",
        "developerName": "Pipeline",
        "description": "Open pipeline",
        "reportFormat": "SUMMARY",
        "folderId": "00l000000000001AAA",
        "reportType": {"label": "Opportunities", "type": "Opportunity"},
        "scope": "organization",
        "currency": "USD",
        "hasDetailRows": True,
        "hasRecordCount": True,
        "showGrandTotal": True,
        "showSubtotals": True,
        "supportsRoleHierarchy": True,
        "division": "West",
        "detailColumns": ["ACCOUNT_NAME", "AMOUNT", "CDF1"],
        "groupingsDown": [
            {
                "name": "STAGE_NAME",
                "sortOrder": "Asc",
                "dateGranularity": "None",
                "sortAggregate": None,
            }
        ],
        "groupingsAcross": [
            {"name": "CLOSE_DATE", "sortOrder": "Asc", "dateGranularity": "Month"},
        ],
        "aggregates": ["s!AMOUNT", "RowCount", "FORMULA1", "u!ACCOUNT_NAME"],
        "reportBooleanFilter": "(1 OR 2) AND 3",
        "reportFilters": [
            {
                "column": "AMOUNT",
                "operator": "greaterThan",
                "value": "1000",
                "filterType": "fieldValue",
                "isRunPageEditable": True,
            },
            {"column": "TYPE", "operator": "equals", "value": "New Business"},
            {
                "column": "AMOUNT",
                "operator": "notEqual",
                "value": "PROJECTED_AMOUNT",
                "filterType": "fieldToField",
            },
        ],
        "standardFilters": [
            {"name": "open", "value": "all"},
            {"name": "probability", "value": "gt90"},
        ],
        "standardDateFilter": {
            "column": "CLOSE_DATE",
            "durationValue": "THIS_FISCAL_YEAR",
            "startDate": None,
            "endDate": None,
        },
        "crossFilters": [
            {
                "relatedEntity": "OpportunityContactRole",
                "primaryEntityField": "OPPORTUNITY_ID",
                "relatedEntityJoinField": "OpportunityId",
                "includesObject": True,
                "criteria": [{"column": "ROLE", "operator": "equals", "value": "Decision Maker"}],
            }
        ],
        "customSummaryFormula": {
            "FORMULA1": {
                "label": "Average Amount",
                "description": "Sum divided by count",
                "formula": "AMOUNT:SUM/RowCount",
                "formulaType": "number",
                "decimalPlaces": 2,
                "downGroup": None,
                "downGroupType": "all",
                "acrossGroup": None,
                "acrossGroupType": "all",
            }
        },
        "customDetailFormula": {
            "CDF1": {
                "label": "Ten Percent",
                "description": None,
                "formula": "AMOUNT * 0.1",
                "formulaType": "number",
                "decimalPlaces": 2,
            }
        },
        "buckets": [
            {
                "devloperName": "Bucket_Stage",
                "developerName": "Bucket_Stage",
                "label": "Stage Group",
                "bucketType": "picklist",
                "sourceColumnName": "STAGE_NAME",
                "nullTreatedAsZero": False,
                "otherBucketLabel": "Other",
                "values": [
                    {
                        "label": "Early",
                        "sourceDimensionValues": ["Prospecting", "Qualification"],
                        "rangeUpperBound": None,
                    }
                ],
            }
        ],
        "chart": {
            "chartType": "Vertical Bar",
            "title": "Pipeline by Stage",
            "groupings": "STAGE_NAME",
            "summaries": ["s!AMOUNT"],
            "hasLegend": False,
            "showChartValues": True,
            "summaryAxisLocations": "Y",
        },
        "sortBy": [{"sortColumn": "AMOUNT", "sortOrder": "Desc"}],
        "topRows": {"rowLimit": 10, "direction": "Desc"},
        "userOrHierarchyFilterId": "005000000000001AAA",
        "historicalSnapshotDates": ["2024-01-01"],
    },
}

PIPELINE_RECORD = {
    "Id": "00O000000000001AAA",
    "Name": "Pipeline",
    "DeveloperName": "Pipeline",
    "FolderName": "Sales Reports",
    "NamespacePrefix": None,
    "OwnerId": "005000000000002AAA",
    "LastRunDate": "2024-01-02T00:00:00.000Z",
    "LastModifiedDate": "2024-01-01T00:00:00.000Z",
}


@pytest.fixture
def refusing_client(make_client):
    """A client whose transport fails the test if any HTTP request is made."""

    def handler(request):
        pytest.fail(f"unexpected HTTP call: {request.method} {request.url}")

    return make_client(handler)


def _error_code(fn) -> str:
    with pytest.raises(ReportLookupError) as exc_info:
        fn()
    return exc_info.value.error_code


# -- query building & validation ---------------------------------------------


def test_list_query_escapes_search_and_maps_formats():
    soql = build_report_list_query(
        {
            "search": "O'Brien_100%",
            "folder_name": "VP's Folder",
            "format": "joined",
            "developer_name": "Pipeline",
            "limit": 25,
        }
    )
    assert "(Name LIKE '%O\\'Brien\\_100\\%%' OR DeveloperName LIKE '%O\\'Brien\\_100\\%%')" in soql
    assert "FolderName = 'VP\\'s Folder'" in soql
    assert "Format = 'MultiBlock'" in soql
    assert "DeveloperName = 'Pipeline'" in soql
    assert soql.endswith("ORDER BY Name LIMIT 25")


def test_list_query_without_criteria_defaults_to_50():
    soql = build_report_list_query()
    assert "WHERE" not in soql
    assert soql.endswith("LIMIT 50")


def test_list_query_trims_search_and_doubles_backslashes():
    soql = build_report_list_query({"search": "  pipe\\line  "})
    assert "LIKE '%pipe\\\\line%'" in soql


def test_lookup_query_accepts_report_url_folder_and_empty_namespace():
    soql = build_report_lookup_query(
        {
            "report_id": (
                "https://example.lightning.force.com/lightning/r/Report/00O000000000001AAA/view"
            ),
            "name": "O'Hara",
            "folder_name": "Sales",
            "namespace_prefix": "",
        }
    )
    assert "Id = '00O000000000001AAA'" in soql
    assert "Name = 'O\\'Hara'" in soql
    assert "FolderName = 'Sales'" in soql
    assert "NamespacePrefix = null" in soql
    assert "https://" not in soql


def test_lookup_query_rejects_missing_identifier():
    assert _error_code(lambda: build_report_lookup_query({"folder_name": "Sales"})) == (
        "MISSING_IDENTIFIER"
    )


def test_format_and_limit_validation():
    assert normalize_report_format("MULTI_BLOCK") == "MultiBlock"
    assert normalize_report_format("Summary") == "Summary"
    assert _error_code(lambda: build_report_list_query({"format": "donut"})) == "INVALID_FORMAT"
    assert _error_code(lambda: build_report_list_query({"limit": 0})) == "INVALID_LIMIT"
    assert _error_code(lambda: build_report_list_query({"limit": 201})) == "INVALID_LIMIT"
    assert _error_code(lambda: build_report_list_query({"limit": True})) == "INVALID_LIMIT"


def test_report_ids_from_id_or_url():
    assert extract_report_id("00O000000000001") == "00O000000000001"
    assert (
        extract_report_id(" https://example.my.salesforce.com/00O000000000001AAA ")
        == "00O000000000001AAA"
    )
    assert_report_id("00O000000000001")
    assert _error_code(lambda: assert_report_id("001000000000001AAA")) == "INVALID_REPORT_ID"


def test_section_selection_defaults_aliases_and_rejects_unknown():
    assert resolve_report_sections(None) == [
        "filters",
        "formulas",
        "columns",
        "groupings",
        "aggregates",
        "buckets",
        "chart",
        "sorting",
    ]
    assert resolve_report_sections(["formulas", "formulas", "filters"]) == ["formulas", "filters"]
    assert resolve_report_sections(["availableFields"]) == ["available_fields"]
    assert _error_code(lambda: resolve_report_sections(["formulas", "rows"])) == "INVALID_SECTION"


# -- describe normalization --------------------------------------------------


def test_describe_normalizes_filters_formulas_aggregates_buckets_and_chart():
    described = normalize_report_describe(PIPELINE_DESCRIBE, PIPELINE_RECORD)

    assert described["report"]["folder_name"] == "Sales Reports"
    assert described["report"]["owner_id"] == "005000000000002AAA"
    assert described["report"]["scope_label"] == "All opportunities"
    assert described["report"]["currency"] == "USD"
    assert described["report"]["historical_snapshot_dates"] == ["2024-01-01"]
    assert described["report"]["report_type"]["api_name"] == "Opportunity"

    filters = described["filters"]
    assert filters["combination"] == "(1 OR 2) AND 3"
    assert filters["explicit_logic"] is True
    assert filters["field_filters"][0]["index"] == 1
    assert filters["field_filters"][0]["column_label"] == "Amount"
    assert filters["field_filters"][1]["filter_type"] == "fieldValue"
    assert filters["field_filters"][2]["filter_type"] == "fieldToField"
    assert filters["field_filters"][2]["value"] == "PROJECTED_AMOUNT"
    assert filters["standard_filters"][0]["label"] == "Opportunity Status"
    assert filters["standard_filters"][0]["value_label"] == "All"
    assert filters["standard_filters"][1]["value_label"] == "> 90%"
    assert filters["date_filter"]["column_label"] == "Close Date"
    assert filters["date_filter"]["duration_label"] == "Current FY"
    assert filters["cross_filters"][0]["includes_object"] is True
    assert filters["cross_filters"][0]["criteria"][0]["index"] == 1
    assert filters["cross_filters"][0]["criteria"][0]["value"] == "Decision Maker"
    assert filters["division_label"] == "West Coast"
    assert filters["role_hierarchy_filter_id"] == "005000000000001AAA"
    assert filters["scope_label"] == "All opportunities"

    assert described["formulas"]["summary"][0]["api_name"] == "FORMULA1"
    assert described["formulas"]["summary"][0]["formula"] == "AMOUNT:SUM/RowCount"
    assert described["formulas"]["summary"][0]["down_group_type"] == "all"
    assert described["formulas"]["row_level"][0]["api_name"] == "CDF1"
    assert described["formulas"]["row_level"][0]["formula"] == "AMOUNT * 0.1"

    assert described["columns"][2]["label"] == "Ten Percent"
    assert described["historical_columns"][0]["api_name"] == "AMOUNT__hst"
    assert described["groupings"]["down"][0]["column_label"] == "Stage"
    assert described["groupings"]["across"][0]["date_granularity"] == "Month"

    by_api = {agg["api_name"]: agg for agg in described["aggregates"]}
    assert by_api["s!AMOUNT"]["summary_type"] == "sum"
    assert by_api["s!AMOUNT"]["column"] == "AMOUNT"
    assert by_api["s!AMOUNT"]["column_label"] == "Amount"
    assert by_api["s!AMOUNT"]["label"] == "Sum of Amount"
    assert by_api["RowCount"]["summary_type"] == "count"
    assert by_api["FORMULA1"]["summary_type"] == "customSummaryFormula"
    assert by_api["FORMULA1"]["formula"] == "AMOUNT:SUM/RowCount"
    assert by_api["u!ACCOUNT_NAME"]["summary_type"] == "unique"
    assert by_api["u!ACCOUNT_NAME"]["column_label"] == "Account Name"

    assert described["buckets"][0]["api_name"] == "Bucket_Stage"
    assert described["buckets"][0]["source_column_label"] == "Stage"
    assert described["buckets"][0]["values"][0]["source_values"] == [
        "Prospecting",
        "Qualification",
    ]

    assert described["charts"][0]["title"] == "Pipeline by Stage"
    assert described["charts"][0]["grouping"] == "STAGE_NAME"
    assert described["charts"][0]["grouping_label"] == "Stage"
    assert described["charts"][0]["summaries"][0]["label"] == "Sum of Amount"
    assert described["charts"][0]["summary_axis_location"] == "Y"
    assert described["sorting"]["top_rows"]["row_limit"] == 10
    assert described["sorting"]["sort_by"][0]["column_label"] == "Amount"

    assert described["summary"]["field_filter_count"] == 3
    assert described["summary"]["cross_filter_count"] == 1
    assert described["summary"]["summary_formula_count"] == 1
    assert described["summary"]["row_level_formula_count"] == 1
    assert described["summary"]["has_chart"] is True
    assert "available_fields" not in described


def test_requested_sections_omit_others_and_keep_summary_counts():
    described = normalize_report_describe(PIPELINE_DESCRIBE, PIPELINE_RECORD, ["formulas"])
    assert described["sections"] == ["formulas"]
    assert described["formulas"]["row_level"][0]["formula"] == "AMOUNT * 0.1"
    assert "filters" not in described
    assert "columns" not in described
    assert "charts" not in described
    assert described["summary"]["field_filter_count"] == 3


def test_available_fields_opt_in_with_filter_operators():
    described = normalize_report_describe(PIPELINE_DESCRIBE, None, ["available_fields"])
    assert "filters" not in described
    assert len(described["available_fields"]) == 1
    field = described["available_fields"][0]
    assert field["entity_column"] == "Opportunity.Amount"
    assert field["formula_eligible"] is True
    assert field["field_to_field_filterable"] is True
    assert "filter_values" not in field
    assert described["filter_operators"]["currency"] == [
        {"name": "greaterThan", "label": "greater than"}
    ]


def test_array_shaped_formulas_and_charts_including_metadata_fields():
    described = normalize_report_describe(
        {
            "reportMetadata": {
                "developerName": "Array_Formulas",
                "customSummaryFormula": [
                    {
                        "developerName": "FORMULA2",
                        "calculatedFormula": "RowCount",
                        "masterLabel": "Count",
                        "datatype": "number",
                        "scale": 0,
                    }
                ],
                "customDetailFormula": [
                    {
                        "name": "CDF2",
                        "formula": "AMOUNT",
                        "label": "Amount Copy",
                        "formulaType": "number",
                        "decimalPlaces": 0,
                    }
                ],
                "aggregates": ["FORMULA2"],
                "buckets": [
                    {
                        "devloperName": "Only_Typo",
                        "label": "T",
                        "bucketType": "number",
                        "sourceColumnName": "AMOUNT",
                        "values": [],
                    }
                ],
                "chart": [
                    {
                        "chartType": "Line",
                        "groupings": "STAGE_NAME",
                        "summaries": ["FORMULA2"],
                        "title": "Trend",
                    }
                ],
            }
        }
    )

    assert described["formulas"]["summary"][0]["api_name"] == "FORMULA2"
    assert described["formulas"]["summary"][0]["formula"] == "RowCount"
    assert described["formulas"]["summary"][0]["label"] == "Count"
    assert described["formulas"]["summary"][0]["formula_type"] == "number"
    assert described["formulas"]["summary"][0]["decimal_places"] == 0
    assert described["formulas"]["row_level"][0]["api_name"] == "CDF2"
    assert described["aggregates"][0]["formula"] == "RowCount"
    assert described["buckets"][0]["api_name"] == "Only_Typo"
    assert described["charts"][0]["chart_type"] == "Line"
    assert described["charts"][0]["summaries"][0]["summary_type"] == "customSummaryFormula"


def test_joined_reports_keep_each_block_filters_and_formulas():
    described = normalize_report_describe(
        {
            "reportMetadata": {
                "id": "00O000000000009AAA",
                "name": "Joined",
                "developerName": "Joined",
                "reportFormat": "MULTI_BLOCK",
                "groupingsDown": [
                    {"name": "ACCOUNT_NAME", "sortOrder": "Asc", "dateGranularity": "None"}
                ],
                "blocks": [
                    {
                        "blockId": "B1",
                        "name": "Opportunities",
                        "developerName": "Opportunities_Block",
                        "reportType": {"label": "Opportunities", "type": "Opportunity"},
                        "detailColumns": ["AMOUNT"],
                        "reportFilters": [
                            {"column": "AMOUNT", "operator": "greaterThan", "value": "5"}
                        ],
                        "customDetailFormula": {
                            "CDF1": {
                                "formula": "AMOUNT",
                                "label": "Amount Copy",
                                "formulaType": "number",
                                "decimalPlaces": 0,
                                "description": None,
                            }
                        },
                        "aggregates": ["RowCount"],
                        "reportBooleanFilter": None,
                    }
                ],
            },
            "reportExtendedMetadata": {
                "detailColumnInfo": {
                    "AMOUNT": {"label": "Amount", "dataType": "currency"},
                    "ACCOUNT_NAME": {"label": "Account Name", "dataType": "string"},
                }
            },
        },
        None,
        ["filters", "formulas", "groupings"],
    )

    assert described["summary"]["block_count"] == 1
    assert described["summary"]["field_filter_count"] == 1
    assert described["summary"]["row_level_formula_count"] == 1
    assert described["groupings"]["down"][0]["column_label"] == "Account Name"
    assert len(described["blocks"]) == 1
    block = described["blocks"][0]
    assert block["block_id"] == "B1"
    assert block["report_type"]["api_name"] == "Opportunity"
    assert block["filters"]["combination"] == "AND"
    assert block["filters"]["explicit_logic"] is False
    assert block["filters"]["field_filters"][0]["column_label"] == "Amount"
    assert block["filters"]["field_filters"][0]["value"] == "5"
    assert block["formulas"]["row_level"][0]["formula"] == "AMOUNT"
    assert "columns" not in block


def test_bare_metadata_payload_and_default_and_logic():
    described = normalize_report_describe(
        {
            "developerName": "Bare",
            "reportFilters": [{"column": "AMOUNT", "operator": "equals", "value": 1}],
            "standardDateFilter": {
                "column": "CLOSE_DATE",
                "durationValue": "CUSTOM",
                "startDate": datetime(2024, 1, 1, tzinfo=timezone.utc),
                "endDate": "2024-02-01",
            },
        }
    )
    assert described["report"]["developer_name"] == "Bare"
    assert described["filters"]["combination"] == "AND"
    assert described["filters"]["explicit_logic"] is False
    assert described["filters"]["field_filters"][0]["value"] == "1"
    assert described["filters"]["date_filter"]["start_date"] == "2024-01-01T00:00:00.000Z"
    assert described["filters"]["date_filter"]["end_date"] == "2024-02-01"


def test_record_fields_fill_identity_when_describe_omits_them():
    described = normalize_report_describe(
        {
            "attributes": {"reportId": "00O000000000001AAA", "reportName": "From Attributes"},
            "reportMetadata": {},
        },
        {"Name": "From Record", "FolderName": "Private", "Id": "00O000000000001AAA"},
    )
    assert described["report"]["name"] == "From Attributes"
    assert described["report"]["folder_name"] == "Private"
    assert described["report"]["id"] == "00O000000000001AAA"
    assert described["summary"]["column_count"] == 0
    assert described["summary"]["has_chart"] is False


def test_empty_and_unusable_describe_payloads_rejected():
    assert _error_code(lambda: normalize_report_describe({})) == "INVALID_DESCRIBE"
    assert _error_code(lambda: normalize_report_describe(None)) == "INVALID_DESCRIBE"


def test_map_report_summary_uses_stable_field_set():
    assert map_report_summary(
        {
            "Id": "00O000000000001AAA",
            "Name": "Pipeline",
            "DeveloperName": "Pipeline",
            "NamespacePrefix": None,
            "Description": None,
            "FolderName": "Sales",
            "Format": "Summary",
            "LastRunDate": None,
            "LastModifiedDate": "2024-01-01T00:00:00.000Z",
            "CreatedDate": "2023-01-01T00:00:00.000Z",
            "OwnerId": "005000000000002AAA",
        }
    ) == {
        "id": "00O000000000001AAA",
        "name": "Pipeline",
        "developer_name": "Pipeline",
        "namespace_prefix": None,
        "description": None,
        "folder_name": "Sales",
        "format": "Summary",
        "last_run_date": None,
        "last_modified_date": "2024-01-01T00:00:00.000Z",
        "created_date": "2023-01-01T00:00:00.000Z",
        "owner_id": "005000000000002AAA",
    }


# -- write plan building & validation ----------------------------------------


def test_write_plan_create_with_columns_and_filters():
    plan = build_report_write_plan(
        {
            "name": "Pipeline",
            "developer_name": "Pipeline",
            "report_type": "Opportunity",
            "description": "Open pipeline",
            "folder_id": "00l000000000001AAA",
            "columns": ["ACCOUNT_NAME", {"api_name": "AMOUNT"}],
            "scope": "organization",
            "filters": {
                "combination": "(1 OR 2) AND 3",
                "explicit_logic": True,
                "field_filters": [
                    {
                        "column": "AMOUNT",
                        "operator": "greaterThan",
                        "value": "1000",
                        "filter_type": "fieldValue",
                        "column_label": "Amount",
                    },
                    {
                        "column": "AMOUNT",
                        "operator": "notEqual",
                        "value": "PROJECTED_AMOUNT",
                        "filter_type": "fieldToField",
                    },
                ],
                "standard_filters": [
                    {"name": "open", "value": "all", "label": "Opportunity Status"}
                ],
                "date_filter": {
                    "column": "CLOSE_DATE",
                    "duration": "THIS_FISCAL_YEAR",
                    "duration_label": "Current FY",
                    "column_label": "Close Date",
                },
                "cross_filters": [
                    {
                        "related_entity": "OpportunityContactRole",
                        "primary_entity_field": "OPPORTUNITY_ID",
                        "related_entity_join_field": "OpportunityId",
                        "includes_object": True,
                        "criteria": [
                            {"column": "ROLE", "operator": "equals", "value": "Decision Maker"}
                        ],
                    }
                ],
            },
        }
    )

    assert plan.action == "create"
    assert plan.folder_name is None
    assert plan.metadata == {
        "name": "Pipeline",
        "developerName": "Pipeline",
        "description": "Open pipeline",
        "folderId": "00l000000000001AAA",
        "reportType": {"type": "Opportunity"},
        "detailColumns": ["ACCOUNT_NAME", "AMOUNT"],
        "scope": "organization",
        "reportBooleanFilter": "(1 OR 2) AND 3",
        "reportFilters": [
            {
                "column": "AMOUNT",
                "operator": "greaterThan",
                "value": "1000",
                "filterType": "fieldValue",
            },
            {
                "column": "AMOUNT",
                "operator": "notEqual",
                "value": "PROJECTED_AMOUNT",
                "filterType": "fieldToField",
            },
        ],
        "standardFilters": [{"name": "open", "value": "all"}],
        "standardDateFilter": {
            "column": "CLOSE_DATE",
            "durationValue": "THIS_FISCAL_YEAR",
            "startDate": None,
            "endDate": None,
        },
        "crossFilters": [
            {
                "relatedEntity": "OpportunityContactRole",
                "primaryEntityField": "OPPORTUNITY_ID",
                "relatedEntityJoinField": "OpportunityId",
                "includesObject": True,
                "criteria": [{"column": "ROLE", "operator": "equals", "value": "Decision Maker"}],
            }
        ],
    }


def test_write_plan_create_with_groupings_formulas_buckets_chart_sort():
    plan = build_report_write_plan(
        {
            "name": "Pipeline",
            "report_type": {"api_name": "Opportunity"},
            "groupings": {
                "down": [
                    {
                        "column": "STAGE_NAME",
                        "sort_order": "desc",
                        "date_granularity": "None",
                        "sort_aggregate": None,
                        "column_label": "Stage",
                    }
                ],
                "across": [{"column": "CLOSE_DATE", "date_granularity": "Month"}],
            },
            "aggregates": [
                {"api_name": "s!AMOUNT"},
                {"summary_type": "count"},
                {"summary_type": "unique", "column": "ACCOUNT_NAME"},
            ],
            "formulas": {
                "summary": [
                    {
                        "label": "Average Amount",
                        "formula": "AMOUNT:SUM/RowCount",
                        "formula_type": "number",
                        "down_group_type": "all",
                    }
                ],
                "row_level": [
                    {
                        "label": "Ten Percent",
                        "formula": "AMOUNT * 0.1",
                        "formula_type": "number",
                        "description": None,
                    }
                ],
            },
            "buckets": [
                {
                    "api_name": "Bucket_Stage",
                    "label": "Stage Group",
                    "bucket_type": "picklist",
                    "source_column": "STAGE_NAME",
                    "other_bucket_label": "Other",
                    "values": [
                        {
                            "label": "Early",
                            "source_values": ["Prospecting"],
                            "range_upper_bound": None,
                        }
                    ],
                }
            ],
            "charts": [
                {
                    "chart_type": "Vertical Bar",
                    "title": "Pipeline by Stage",
                    "grouping": "STAGE_NAME",
                    "summaries": [{"api_name": "s!AMOUNT", "label": "Sum of Amount"}],
                    "has_legend": False,
                    "show_chart_values": True,
                    "summary_axis_location": "Y",
                }
            ],
            "sorting": {
                "sort_by": [{"column": "AMOUNT", "sort_order": "Desc", "column_label": "Amount"}],
                "top_rows": {"row_limit": 10, "direction": "Desc"},
            },
            "has_detail_rows": True,
        }
    )

    assert plan.metadata["reportFormat"] == "MATRIX"
    assert plan.metadata["groupingsDown"] == [
        {
            "name": "STAGE_NAME",
            "sortOrder": "Desc",
            "dateGranularity": "None",
            "sortAggregate": None,
        }
    ]
    assert plan.metadata["groupingsAcross"] == [
        {"name": "CLOSE_DATE", "sortOrder": "Asc", "dateGranularity": "Month"}
    ]
    assert plan.metadata["aggregates"] == ["s!AMOUNT", "RowCount", "u!ACCOUNT_NAME", "FORMULA1"]
    assert plan.metadata["detailColumns"] == ["CDF1"]
    assert plan.metadata["customSummaryFormula"]["FORMULA1"]["formula"] == "AMOUNT:SUM/RowCount"
    assert plan.metadata["customSummaryFormula"]["FORMULA1"]["decimalPlaces"] == 2
    assert plan.metadata["customSummaryFormula"]["FORMULA1"]["acrossGroupType"] == "all"
    assert plan.metadata["customDetailFormula"]["CDF1"]["formula"] == "AMOUNT * 0.1"
    assert plan.metadata["buckets"][0]["developerName"] == "Bucket_Stage"
    assert plan.metadata["buckets"][0]["values"][0]["sourceDimensionValues"] == ["Prospecting"]
    assert plan.metadata["chart"][0]["groupings"] == "STAGE_NAME"
    assert plan.metadata["chart"][0]["summaries"] == ["s!AMOUNT"]
    assert plan.metadata["chart"][0]["summaryAxisLocations"] == "Y"
    assert plan.metadata["sortBy"] == [{"sortColumn": "AMOUNT", "sortOrder": "Desc"}]
    assert plan.metadata["topRows"] == {"rowLimit": 10, "direction": "Desc"}
    assert plan.metadata["hasDetailRows"] is True
    assert plan.metadata["reportType"]["type"] == "Opportunity"


def test_write_plan_partial_edit_replaces_only_sent_sections():
    plan = build_report_write_plan(
        {
            "report_id": (
                "https://example.lightning.force.com/lightning/r/Report/00O000000000001AAA/view"
            ),
            "filters": {
                "combination": "and",
                "field_filters": [],
            },
            "chart": None,
            "sorting": {"top_rows": None},
        }
    )

    assert plan.action == "update"
    assert plan.report_id == "00O000000000001AAA"
    assert plan.metadata == {
        "reportBooleanFilter": None,
        "reportFilters": [],
        "chart": None,
        "topRows": None,
    }


def test_write_plan_empty_arrays_clear_sections():
    plan = build_report_write_plan(
        {
            "report_id": "00O000000000001AAA",
            "columns": [],
            "aggregates": [],
            "buckets": [],
            "groupings": {"down": [], "across": []},
            "formulas": {"summary": [], "row_level": []},
            "sorting": {"sort_by": []},
        }
    )
    assert plan.metadata == {
        "detailColumns": [],
        "aggregates": [],
        "buckets": [],
        "groupingsDown": [],
        "groupingsAcross": [],
        "customSummaryFormula": {},
        "customDetailFormula": {},
        "sortBy": [],
    }


def test_write_plan_raw_metadata_base_and_structured_overrides():
    plan = build_report_write_plan(
        {
            "report_id": "00O000000000001AAA",
            "name": "Renamed",
            "report_metadata": {
                "attributes": {"reportId": "00O000000000001AAA"},
                "reportExtendedMetadata": {},
                "reportTypeMetadata": {},
                "reportMetadata": {
                    "id": "00O000000000001AAA",
                    "supportsRoleHierarchy": True,
                    "name": "Old",
                    "detailColumns": ["ACCOUNT.NAME"],
                    "reportFormat": "TABULAR",
                },
            },
            "formulas": {
                "row_level": [
                    {
                        "api_name": "CDF1",
                        "label": "Copy",
                        "formula": "AMOUNT",
                        "formula_type": "number",
                    }
                ]
            },
        }
    )

    assert plan.metadata["name"] == "Renamed"
    assert "id" not in plan.metadata
    assert "supportsRoleHierarchy" not in plan.metadata
    assert plan.metadata["detailColumns"] == ["ACCOUNT.NAME", "CDF1"]
    assert plan.metadata["reportFormat"] == "TABULAR"
    assert plan.metadata["customDetailFormula"]["CDF1"]["decimalPlaces"] == 2


def test_write_plan_percent_scale_and_text_formula_decimal_places():
    plan = build_report_write_plan(
        {
            "report_id": "00O000000000001AAA",
            "formulas": {
                "summary": [
                    {
                        "api_name": "FORMULA2",
                        "label": "Pct",
                        "formula": "1",
                        "formula_type": "percent",
                        "decimal_places": 0,
                    }
                ],
                "row_level": [
                    {
                        "api_name": "CDF2",
                        "label": "Label",
                        "formula": "ACCOUNT_NAME",
                        "formula_type": "text",
                    }
                ],
            },
        }
    )
    assert plan.metadata["customSummaryFormula"]["FORMULA2"]["decimalPlaces"] == 0
    assert plan.metadata["customDetailFormula"]["CDF2"]["decimalPlaces"] is None
    assert "detailColumns" not in plan.metadata
    assert "aggregates" not in plan.metadata


def test_write_plan_folder_lookup_and_folder_id_precedence():
    plan = build_report_write_plan(
        {
            "name": "Pipeline",
            "report_type": "AccountList",
            "folder_name": "VP's Folder",
        }
    )
    assert plan.folder_name == "VP's Folder"
    assert "folderId" not in plan.metadata
    query = build_report_folder_query("VP's Folder")
    assert "Name = 'VP\\'s Folder'" in query
    assert "Type = 'Report'" in query

    with_id = build_report_write_plan(
        {
            "name": "Pipeline",
            "report_type": "AccountList",
            "folder_id": "00l000000000001AAA",
            "folder_name": "Sales",
        }
    )
    assert with_id.folder_name is None
    assert with_id.metadata["folderId"] == "00l000000000001AAA"


def test_write_plan_validation_errors():
    assert _error_code(lambda: build_report_write_plan({})) == "MISSING_NAME"
    assert _error_code(lambda: build_report_write_plan({"name": "Pipeline"})) == (
        "MISSING_REPORT_TYPE"
    )
    assert _error_code(lambda: build_report_write_plan({"report_id": "00O000000000001AAA"})) == (
        "MISSING_CHANGES"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan({"report_id": "001000000000001AAA", "name": "X"})
        )
        == "INVALID_REPORT_ID"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan({"name": "P" * 41, "report_type": "Opportunity"})
        )
        == "INVALID_NAME"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan(
                {"report_id": "00O000000000001AAA", "developer_name": "1bad"}
            )
        )
        == "INVALID_DEVELOPER_NAME"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan(
                {"report_id": "00O000000000001AAA", "report_format": "donut"}
            )
        )
        == "INVALID_FORMAT"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan(
                {
                    "report_id": "00O000000000001AAA",
                    "formulas": {
                        "summary": [{"label": "X", "formula": "1", "formula_type": "text"}]
                    },
                }
            )
        )
        == "INVALID_FORMULA"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan(
                {
                    "report_id": "00O000000000001AAA",
                    "formulas": {
                        "summary": [
                            {
                                "api_name": "FORMULA1",
                                "label": "A",
                                "formula": "1",
                                "formula_type": "number",
                            },
                            {
                                "api_name": "FORMULA1",
                                "label": "B",
                                "formula": "2",
                                "formula_type": "number",
                            },
                        ]
                    },
                }
            )
        )
        == "INVALID_FORMULA"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan(
                {
                    "report_id": "00O000000000001AAA",
                    "filters": {"field_filters": [{"column": "AMOUNT", "operator": "greaterThan"}]},
                }
            )
        )
        == "INVALID_FILTER"
    )
    assert (
        _error_code(
            lambda: build_report_write_plan(
                {"report_id": "00O000000000001AAA", "chart": {"chart_type": "Bar"}}
            )
        )
        == "INVALID_CHART"
    )


def test_write_plan_summary_default_and_explicit_tabular():
    summary = build_report_write_plan(
        {
            "name": "By Stage",
            "report_type": "Opportunity",
            "groupings": {"down": [{"column": "STAGE_NAME"}]},
        }
    )
    assert summary.metadata["reportFormat"] == "SUMMARY"

    tabular = build_report_write_plan(
        {
            "report_id": "00O000000000001AAA",
            "report_format": "tabular",
            "groupings": {"down": [{"column": "STAGE_NAME"}]},
        }
    )
    assert tabular.metadata["reportFormat"] == "TABULAR"


def test_write_plan_joined_format_cleared_fields_and_aggregates():
    plan = build_report_write_plan(
        {
            "report_id": "00O000000000001AAA",
            "report_format": "joined",
            "description": None,
            "currency": None,
            "aggregates": [
                {"summary_type": "average", "column": "AMOUNT"},
                {"summary_type": "min", "column": "AMOUNT"},
                {"summary_type": "max", "column": "AMOUNT"},
            ],
        }
    )
    assert plan.metadata["reportFormat"] == "MULTI_BLOCK"
    assert plan.metadata["description"] is None
    assert plan.metadata["currency"] is None
    assert plan.metadata["aggregates"] == ["a!AMOUNT", "m!AMOUNT", "x!AMOUNT"]


def test_write_plan_also_accepts_camel_case_nested_keys():
    plan = build_report_write_plan(
        {
            "name": "Open pipeline",
            "reportType": "Opportunity",
            "filters": {
                "fieldFilters": [{"column": "AMOUNT", "operator": "greaterThan", "value": "1000"}]
            },
            "formulas": {
                "rowLevel": [
                    {"label": "Ten Percent", "formula": "AMOUNT * 0.1", "formulaType": "number"}
                ]
            },
        }
    )
    assert plan.metadata["reportType"] == {"type": "Opportunity"}
    assert plan.metadata["reportFilters"][0]["value"] == "1000"
    assert plan.metadata["detailColumns"] == ["CDF1"]


# -- HTTP-mocked tool handler tests ------------------------------------------


def test_handle_list_reports(make_client):
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["q"] = request.url.params["q"]
        return json_response({"totalSize": 1, "done": True, "records": [PIPELINE_RECORD]})

    with make_client(handler) as client:
        payload = json.loads(
            handle_list_reports(client, {"search": "Pipe", "format": "summary", "limit": 10})
        )
    assert seen["path"].endswith("/query/")
    assert "Format = 'Summary'" in seen["q"]
    assert payload["count"] == 1
    assert payload["limit"] == 10
    assert payload["criteria"] == {
        "search": "Pipe",
        "folder_name": None,
        "format": "Summary",
        "developer_name": None,
    }
    assert payload["reports"][0]["id"] == "00O000000000001AAA"


def test_handle_describe_report_fetches_record_then_describe(make_client):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/query/"):
            return json_response({"totalSize": 1, "done": True, "records": [PIPELINE_RECORD]})
        assert request.url.path.endswith("/analytics/reports/00O000000000001AAA/describe")
        return json_response(PIPELINE_DESCRIBE)

    with make_client(handler) as client:
        payload = json.loads(
            handle_describe_report(client, {"name": "Pipeline", "include": ["filters", "formulas"]})
        )
    assert len(calls) == 2
    assert payload["sections"] == ["filters", "formulas"]
    assert payload["report"]["folder_name"] == "Sales Reports"
    assert payload["formulas"]["summary"][0]["formula"] == "AMOUNT:SUM/RowCount"
    assert "columns" not in payload


def test_handle_describe_report_not_found_and_multiple_matches(make_client):
    with make_client(lambda req: json_response({"records": []})) as client:
        with pytest.raises(ReportLookupError) as exc_info:
            handle_describe_report(client, {"name": "Missing"})
        assert exc_info.value.error_code == "NOT_FOUND"

    two = [PIPELINE_RECORD, {**PIPELINE_RECORD, "Id": "00O000000000002AAA", "FolderName": "Other"}]
    with make_client(lambda req: json_response({"records": two})) as client:
        with pytest.raises(ReportLookupError) as exc_info:
            handle_describe_report(client, {"name": "Pipeline"})
        assert exc_info.value.error_code == "MULTIPLE_MATCHES"
        assert "00O000000000002AAA" in exc_info.value.message


def test_handle_describe_report_rejects_bad_id_without_http(refusing_client):
    with refusing_client as client, pytest.raises(ReportLookupError) as exc_info:
        handle_describe_report(client, {"report_id": "001000000000001AAA"})
    assert exc_info.value.error_code == "INVALID_REPORT_ID"


def test_handle_save_report_blocks_without_confirm(refusing_client):
    args = {
        "name": "Open pipeline",
        "report_type": "Opportunity",
        "columns": ["OPPORTUNITY_NAME", "AMOUNT"],
    }
    with refusing_client as client:
        text = handle_save_report(client, args)
    assert text.startswith("CONFIRMATION REQUIRED")
    assert "no changes were made" in text
    assert "Open pipeline" in text

    with refusing_client as client:
        text_str = handle_save_report(client, {**args, "confirm": "true"})
    assert text_str.startswith("CONFIRMATION REQUIRED")


def test_handle_save_report_validates_before_confirm(refusing_client):
    with refusing_client as client, pytest.raises(ReportLookupError) as exc_info:
        handle_save_report(client, {})
    assert exc_info.value.error_code == "MISSING_NAME"


def test_handle_save_report_create_with_folder_name(make_client):
    seen = {}

    def handler(request):
        if request.url.path.endswith("/query/"):
            seen["folder_query"] = request.url.params["q"]
            return json_response(
                {
                    "records": [
                        {"Id": "00l000000000009AAA", "Name": "sales", "DeveloperName": "sales"},
                        {"Id": "00l000000000001AAA", "Name": "Sales", "DeveloperName": "Sales"},
                    ]
                }
            )
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return json_response(PIPELINE_DESCRIBE, status=200)

    with make_client(handler) as client:
        payload = json.loads(
            handle_save_report(
                client,
                {
                    "name": "Pipeline",
                    "report_type": "Opportunity",
                    "folder_name": "Sales",
                    "columns": ["ACCOUNT_NAME", "AMOUNT"],
                    "confirm": True,
                },
            )
        )
    assert "FROM Folder" in seen["folder_query"]
    assert seen["method"] == "POST"
    assert seen["path"].endswith("/analytics/reports")
    assert seen["body"]["reportMetadata"]["folderId"] == "00l000000000001AAA"
    assert payload["action"] == "created"
    assert payload["report"]["id"] == "00O000000000001AAA"


def test_handle_save_report_update_patches_endpoint(make_client):
    seen = {}

    def handler(request):
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return json_response(PIPELINE_DESCRIBE)

    with make_client(handler) as client:
        payload = json.loads(
            handle_save_report(
                client,
                {
                    "report_id": "00O000000000001AAA",
                    "filters": {"combination": "AND", "field_filters": []},
                    "confirm": True,
                },
            )
        )
    assert seen["method"] == "PATCH"
    assert seen["path"].endswith("/analytics/reports/00O000000000001AAA")
    assert seen["body"] == {"reportMetadata": {"reportBooleanFilter": None, "reportFilters": []}}
    assert payload["action"] == "updated"


def test_handle_save_report_handles_non_describe_response(make_client):
    with make_client(lambda req: json_response({"id": "00O000000000001AAA"})) as client:
        payload = json.loads(
            handle_save_report(
                client,
                {"name": "Simple", "report_type": "Opportunity", "confirm": True},
            )
        )
    assert payload == {"action": "created", "saved": {"id": "00O000000000001AAA"}}


def test_handle_save_report_folder_not_found_and_ambiguous(make_client):
    with make_client(lambda req: json_response({"records": []})) as client:
        with pytest.raises(ReportLookupError) as exc_info:
            handle_save_report(
                client,
                {
                    "name": "Pipeline",
                    "report_type": "Opportunity",
                    "folder_name": "Missing",
                    "confirm": True,
                },
            )
        assert exc_info.value.error_code == "NOT_FOUND"

    ambiguous = [
        {"Id": "00l000000000001AAA", "Name": "Sales", "DeveloperName": "Sales_1"},
        {"Id": "00l000000000002AAA", "Name": "Sales", "DeveloperName": "Sales_2"},
    ]
    with make_client(lambda req: json_response({"records": ambiguous})) as client:
        with pytest.raises(ReportLookupError) as exc_info:
            handle_save_report(
                client,
                {
                    "name": "Pipeline",
                    "report_type": "Opportunity",
                    "folder_name": "Sales",
                    "confirm": True,
                },
            )
        assert exc_info.value.error_code == "MULTIPLE_MATCHES"


def test_dispatch_tool_formats_report_validation_errors(fake_home):
    text = dispatch_tool("save_report", {"confirm": True})
    assert text.startswith("ERROR: MISSING_NAME:")


def test_client_validates_report_id_segment(refusing_client):
    with refusing_client as client:
        with pytest.raises(SalesforceApiError):
            client.describe_report("../sobjects")
        with pytest.raises(SalesforceApiError):
            client.update_report("00O/../../x", {"name": "Bad"})
