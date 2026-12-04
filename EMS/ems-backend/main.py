import logging
import os
import secrets

from fastapi import FastAPI, Request, status, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError

from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from config import CORS_ORIGINS, SPREADSHEET_ID, get_service_account_info
from sheets_client import _get_service, _execute_with_retry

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


app.include_router(auth_router.router, prefix="/api/auth")
app.include_router(employee_router.router)
app.include_router(admin_router.router)