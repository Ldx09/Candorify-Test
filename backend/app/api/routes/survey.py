"""Survey, public results numbers and reminder emails.

Protected (login, own answers only):
    POST  /api/survey/start        the user reached the survey step of a check (the survey is now required)
    POST  /api/survey/follow-up    submit the survey (deletes the bill), or a later follow-up
    GET   /api/survey/mine         survey status for the dashboard and the survey lock
    PATCH /api/survey/{id}         update a "waiting" / "not contacted" answer
Public:
    GET   /api/stats/public        the numbers on the results page (cached ~60 seconds)
    POST  /api/survey/unsubscribe  the "Unsubscribe" link in a reminder email (a signed token, no login)
Internal:
    POST  /api/internal/send-reminders   daily GitHub Actions job, needs the X-Cron-Secret header
"""
import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.core.security import decode_purpose_token
from app.models.user import User
from app.schemas.survey import (LabTest, PublicStats, ReminderRun, SurveyIn, SurveyMine, SurveyOut, SurveyStart,
                                SurveyUpdate, UnsubscribeIn)
from app.services import lab_test
from app.services import survey as svc
from app.services.email import UNSUBSCRIBE

router = APIRouter(prefix="/survey", tags=["survey"])
public_router = APIRouter(prefix="/api", tags=["survey"])
internal_router = APIRouter(prefix="/api/internal", tags=["internal"], include_in_schema=False)


@router.post("/start", response_model=SurveyOut)
def start(body: SurveyStart, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.start_survey(db, user, body)


@router.post("/follow-up", response_model=SurveyOut)
def follow_up(body: SurveyIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.submit_survey(db, user, body)


@router.get("/mine", response_model=SurveyMine)
def mine(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return svc.my_surveys(db, user)


@router.patch("/{survey_id}", response_model=SurveyOut)
def update(survey_id: int, body: SurveyUpdate, user: User = Depends(get_current_user),
           db: Session = Depends(get_db)):
    return svc.update_survey(db, user, survey_id, body)


@public_router.get("/stats/public", response_model=PublicStats)
def stats(response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"   # the server already caches; browsers always ask again
    return svc.public_stats(db)


@public_router.get("/stats/lab-test", response_model=LabTest)
def lab(response: Response):
    """New made-up bills on every run (results are reused for 30 seconds). Nothing is stored."""
    response.headers["Cache-Control"] = "no-store"
    return lab_test.cached_run()


@public_router.post("/survey/unsubscribe", status_code=status.HTTP_204_NO_CONTENT)
def unsubscribe(body: UnsubscribeIn, db: Session = Depends(get_db)):
    user_id = decode_purpose_token(body.token, UNSUBSCRIBE)
    if user_id is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This unsubscribe link isn't valid anymore.")
    svc.unsubscribe(db, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@internal_router.post("/send-reminders", response_model=ReminderRun)
def send_reminders(x_cron_secret: str | None = Header(default=None), db: Session = Depends(get_db)):
    expected = settings.INTERNAL_CRON_SECRET
    if not expected:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Reminders are turned off (INTERNAL_CRON_SECRET).")
    if not x_cron_secret or not hmac.compare_digest(x_cron_secret.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not allowed")
    return svc.send_reminders(db)