from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import decode_access_token
from app.models.user import User, get_user_by_id

bearer = HTTPBearer(auto_error=False)


def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> User:
    """Add this to any route that only logged-in users may reach."""
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please log in to continue",
                            headers={"WWW-Authenticate": "Bearer"})
    user_id = decode_access_token(creds.credentials)
    user = get_user_by_id(db, user_id) if user_id is not None else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Your session has expired. Please log in again",
                            headers={"WWW-Authenticate": "Bearer"})
    return user



def survey_done(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> User:
    """For routes that START a new bill check: 409 survey_required while the last check's survey is missing."""
    from app.services.survey import require_no_pending_survey   # local import: avoids an import cycle
    require_no_pending_survey(db, user)
    return user



def premium_user(user: User = Depends(get_current_user)) -> User:
    """For Premium features: 402 unless the user is on Premium (or PREMIUM_FOR_EVERYONE is on)."""
    if not user.premium_features:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, "This is part of Candorify Premium.")
    return user