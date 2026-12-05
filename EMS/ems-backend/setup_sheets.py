"""Safely initialize missing EMS tabs in the configured Google Spreadsheet.

Run ``python setup_sheets.py`` to validate and preview. Run
``python setup_sheets.py --apply`` to create missing tabs and their header rows.
Existing tabs and their data are never modified.
"""
import argparse

from sheets_client import SPREADSHEET_ID, _execute_with_retry, _get_service


TABS = {
    "Users": ["ID", "Email", "PasswordHash", "Role", "EmployeeID", "IsActive", "CreatedAt"],
    "Employees": [
        "ID", "EmployeeCode", "Name", "Email", "Phone", "DOB", "Designation",
        "DepartmentID", "RoleTitle", "Address", "JoinedDate", "IsActive",
    ],
    "Departments": ["ID", "Name", "Description", "IsActive"],
    "Attendance": ["ID", "EmployeeID", "AttendanceDate", "CheckIn", "CheckOut", "Status"],
    "Tasks": [
        "ID", "EmployeeID", "ClientName", "ProjectName", "Description", "Status",
        "Priority", "Remarks", "TaskDate", "AdminStatus", "AdminRemarks",
        "CreatedAt", "UpdatedAt",
    ],
    "LeaveRequests": [
        "ID", "EmployeeID", "LeaveType", "FromDate", "ToDate", "Reason", "Status",
        "AdminRemarks", "ReviewedBy", "CreatedAt", "UpdatedAt",
    ],
    "Holidays": ["ID", "Date", "Name"],
    "Notifications": ["ID", "EmployeeID", "Type", "Message", "RelatedID", "IsRead", "CreatedAt"],
    "Photos": ["EmployeeID", "Photo", "UpdatedAt"],
}


def _read_spreadsheet(sheets):
    metadata = _execute_with_retry(
        sheets.get(spreadsheetId=SPREADSHEET_ID, fields="sheets.properties.sheetId,sheets.properties.title"),
        "list spreadsheet tabs",
    )
    existing = {
        sheet["properties"]["title"]: sheet["properties"]["sheetId"]
        for sheet in metadata.get("sheets", [])
    }

    discrepancies = []
    for tab, expected in TABS.items():
        if tab not in existing:
            continue

        result = _execute_with_retry(
            sheets.values().get(spreadsheetId=SPREADSHEET_ID, range=f"{tab}!1:1"),
            f"read '{tab}' headers",
        )
        values = result.get("values", [])
        headers = [str(header) for header in (values[0] if values else [])]
        missing = [header for header in expected if header not in headers]
        duplicated = [header for header in expected if headers.count(header) > 1]

        if missing:
            discrepancies.append(f"{tab}: missing required headers: {', '.join(missing)}")
        if duplicated:
            discrepancies.append(f"{tab}: duplicate required headers: {', '.join(duplicated)}")
        if not missing and not duplicated:
            positions = [headers.index(header) for header in expected]
            if positions != sorted(positions):
                discrepancies.append(
                    f"{tab}: required headers are not in canonical order: "
                    f"{', '.join(expected)}"
                )

    return existing, discrepancies


def _create_requests(existing):
    next_sheet_id = max(existing.values(), default=-1) + 1
    requests = []

    for tab, headers in TABS.items():
        if tab in existing:
            continue

        sheet_id = next_sheet_id
        next_sheet_id += 1
        requests.append({
            "addSheet": {
                "properties": {
                    "sheetId": sheet_id,
                    "title": tab,
                }
            }
        })
        requests.append({
            "updateCells": {
                "start": {
                    "sheetId": sheet_id,
                    "rowIndex": 0,
                    "columnIndex": 0,
                },
                "rows": [{
                    "values": [
                        {"userEnteredValue": {"stringValue": header}}
                        for header in headers
                    ]
                }],
                "fields": "userEnteredValue",
            }
        })

    return requests


def initialize_spreadsheet(sheets, *, apply=False):
    """Inspect the configured spreadsheet and optionally create absent EMS tabs."""
    existing, discrepancies = _read_spreadsheet(sheets)
    missing_tabs = [tab for tab in TABS if tab not in existing]
    created_tabs = []

    if apply and not discrepancies and missing_tabs:
        _execute_with_retry(
            sheets.batchUpdate(
                spreadsheetId=SPREADSHEET_ID,
                body={"requests": _create_requests(existing)},
            ),
            "create missing EMS tabs and headers",
        )
        created_tabs = missing_tabs

    return {
        "existing_tabs": list(existing),
        "missing_tabs": missing_tabs,
        "created_tabs": created_tabs,
        "validation_errors": discrepancies,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Preview or create missing EMS spreadsheet tabs.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without writing (the default).",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Create missing tabs. Without this flag, the script only previews changes.",
    )
    args = parser.parse_args()

    sheets = _get_service().spreadsheets()
    result = initialize_spreadsheet(sheets, apply=args.apply)
    discrepancies = result["validation_errors"]

    if discrepancies:
        print("Spreadsheet schema discrepancies found; no changes made:")
        for discrepancy in discrepancies:
            print(f"  - {discrepancy}")
        raise SystemExit(1)

    missing_tabs = result["missing_tabs"]
    if not missing_tabs:
        print("All nine EMS tabs already exist with the expected headers.")
    else:
        print("Missing EMS tabs:")
        for tab in missing_tabs:
            print(f"  - {tab}: {', '.join(TABS[tab])}")

    if "Sheet1" in result["existing_tabs"]:
        print("Existing 'Sheet1' will be left untouched.")

    if not args.apply:
        print("Dry run only; no spreadsheet changes were made.")
        if missing_tabs:
            print("Run 'python setup_sheets.py --apply' to create the missing tabs.")
        return

    if not missing_tabs:
        print("Nothing to create; no spreadsheet changes were made.")
        return

    print(f"Created {len(result['created_tabs'])} EMS tab(s). Existing tabs and data were not changed.")


if __name__ == "__main__":
    main()
