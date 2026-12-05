import logging
import os
import secrets

from fastapi import FastAPI, Request, status, Header, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from typing import Literal

from google.auth.exceptions import GoogleAuthError
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from config import CORS_ORIGINS, SPREADSHEET_ID, get_service_account_info
from sheets_client import _get_service, _execute_with_retry, SheetError
from setup_sheets import initialize_spreadsheet as initialize_sheet_tabs

from routers import auth as auth_router
from routers import employee as employee_router
from routers import admin as admin_router
from routers.auth import limiter


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

logger = logging.getLogger("ems")

app = FastAPI(title="EMS API", version="1.0.0")


class SheetsInitializationRequest(BaseModel):
    mode: Literal["dry-run", "apply"] = "dry-run"
    confirmation: str | None = None


app.state.limiter = limiter
app.add_exception_handler(
    RateLimitExceeded,
    _rate_limit_exceeded_handler,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS or ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    request: Request,
    exc: RequestValidationError
):
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content={
            "error": True,
            "code": "VALIDATION_ERROR",
            "message": str(exc.errors()),
        },
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(
    request: Request,
    exc: Exception
):
    logger.exception(
        "Unhandled error on %s %s",
        request.method,
        request.url.path,
    )

    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "error": True,
            "code": "INTERNAL_ERROR",
            "message": "Something went wrong",
        },
    )


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/api/diagnostics/service-account-email")
def service_account_email(
    x_ems_diagnostic_token: str = Header(default="")
):
    expected = os.environ.get("EMS_DIAGNOSTIC_TOKEN", "")

    if not expected or not secrets.compare_digest(
        x_ems_diagnostic_token,
        expected,
    ):
        raise HTTPException(
            status_code=403,
            detail="Forbidden",
        )

    info = get_service_account_info()

    request = _get_service().spreadsheets().get(
        spreadsheetId=SPREADSHEET_ID,
        fields="spreadsheetId,properties.title,sheets.properties",
    )

    spreadsheet = _execute_with_retry(
        request,
        "verify spreadsheet access",
    )

    return {
        "credential_type": info.get("type"),
        "client_email": info.get("client_email"),
        "spreadsheet_id": spreadsheet.get("spreadsheetId"),
        "spreadsheet_title": spreadsheet.get("properties", {}).get("title"),
        "tabs": [
            sheet.get("properties", {}).get("title")
            for sheet in spreadsheet.get("sheets", [])
        ],
        "access": "success",
    }


@app.post("/api/diagnostics/initialize-sheets")
@limiter.limit("5/minute")
def initialize_sheets(
    request: Request,
    payload: SheetsInitializationRequest = Body(default=SheetsInitializationRequest()),
    x_ems_sheets_init_token: str = Header(default=""),
):
    expected = os.environ.get("EMS_SHEETS_INIT_TOKEN", "")
    if not expected or not x_ems_sheets_init_token or not secrets.compare_digest(
        x_ems_sheets_init_token,
        expected,
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    if payload.mode == "apply" and payload.confirmation != "INITIALIZE_MISSING_EMS_TABS":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Exact confirmation is required for apply mode",
        )

    try:
        result = initialize_sheet_tabs(
            _get_service().spreadsheets(),
            apply=payload.mode == "apply",
        )
    except (SheetError, RuntimeError, ValueError, OSError, GoogleAuthError):
        logger.error("Sheets initialization failed; details suppressed")
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "mode": payload.mode,
                "planned_tabs": [],
                "created_tabs": [],
                "validation_errors": ["Spreadsheet operation failed; details were suppressed."],
            },
        )

    validation_errors = result["validation_errors"]
    if validation_errors:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "mode": payload.mode,
                "planned_tabs": [],
                "created_tabs": [],
                "validation_errors": validation_errors,
            },
        )

    return {
        "mode": payload.mode,
        "planned_tabs": result["missing_tabs"] if payload.mode == "dry-run" else [],
        "created_tabs": result["created_tabs"],
        "validation_errors": [],
    }


app.include_router(auth_router.router, prefix="/api/auth")
app.include_router(employee_router.router)
app.include_router(admin_router.router)