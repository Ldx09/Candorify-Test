import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

from app.api.deps import get_current_user
from app.api.routes import (account, assistance, auth, billing, bills, clara, eob, letters, oauth, survey,
                            translate, upload)
from app.core.config import settings
from app.core.database import Base, check_connection, engine
from app.core.schema_upgrade import add_missing_columns
from app.core.errors import register_error_handlers
from app.core.http_security import add_http_security
from app.models import answer_record, bill_record, flag_record, missing_code_record, survey as survey_model  # noqa: F401  (registers the tables for create_all)
from app.models.user import User
from app.schemas.auth import UserOut
from app.services.retention import RetentionScheduler

logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s: %(message)s")
retention = RetentionScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    check_connection()  # stops the server with a clear message if the database is unreachable
    Base.metadata.create_all(bind=engine)  # creates missing tables; never changes existing ones
    add_missing_columns(engine)  # adds new columns (e.g. bills.payments) to tables made before them
    retention.start()  # deletes expired bills now and every RETENTION_SWEEP_MINUTES
    yield
    retention.stop()


app = FastAPI(
    title="Candorify API", version="0.9.0", lifespan=lifespan,
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)
register_error_handlers(app)
add_http_security(app)  # HTTPS redirect in production + security headers

# CORS: only the frontend origins listed in settings.CORS_ORIGINS may call the API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# ---- Public routes (no login needed) ----
app.include_router(auth.router)  # /api/auth/signup (/register), /api/auth/login
app.include_router(oauth.router)  # /api/auth/google/login, /api/auth/google/callback (Sign in with Google)
app.include_router(translate.public_router)  # /api/languages
app.include_router(clara.router)  # /api/clara/start, /api/clara/ask (help assistant)
app.include_router(assistance.router)  # /api/assistance/check (public, nothing stored)
app.include_router(billing.public_router)  # /api/billing/config, /api/billing/webhook (Stripe)
app.include_router(survey.public_router)  # /api/stats/public (results page), /api/survey/unsubscribe (email link)
app.include_router(survey.internal_router)  # /api/internal/send-reminders (daily job, X-Cron-Secret header)
@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root():
    # The backend has no pages of its own: opening its address sends people to the website.
    return RedirectResponse(settings.FRONTEND_URL.rstrip("/") + "/home.html", status_code=307)

# ---- Protected app routes (login required) ----
# requireAuth: every route added to `protected` returns 401 unless a valid token is sent.
protected = APIRouter(prefix="/api", dependencies=[Depends(get_current_user)])


@protected.get("/me", response_model=UserOut, tags=["account"])
def me(user: User = Depends(get_current_user)):
    """Returns the logged-in user. Requires: Authorization: Bearer <token>"""
    return user


protected.include_router(account.router)    # DELETE /api/me
protected.include_router(bills.router)      # /api/bills (list, create, sample, get, delete, check, questions, translate)
protected.include_router(translate.router)  # /api/translate?code=, /api/translate/text
protected.include_router(letters.router)    # /api/letters
protected.include_router(upload.router)     # /api/upload/pdf, /api/upload/sample, /api/upload/review
protected.include_router(eob.router)        # /api/bills/{id}/eob, /eob-text (compare with the insurance EOB)
protected.include_router(billing.router)    # /api/billing/checkout, /session/{id}, /cancel, /resume (Premium)
protected.include_router(survey.router)     # /api/survey/start, /follow-up, /mine, /{id}
app.include_router(protected)