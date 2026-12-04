import os
from fastapi import APIRouter, Depends, HTTPException, status
from app.schemas.auth import LoginRequest
from app.core.config import settings
from app.db.database import db_helper
from app.auth.deps import get_authenticated_user
from app.shared.auth import (
    authenticate_local_user_async,
    authenticate_sso_user,
    get_auth_mode,
    issue_local_login_response,
)

router = APIRouter(
    prefix="/auth",
    tags=["auth"]
)


@router.get("/mode")
async def auth_mode():
    return {"auth_mode": get_auth_mode(), "service": "portal-inventory"}


@router.post("/login")
async def login(login_data: LoginRequest):
    if get_auth_mode() == "sso":
        res = await authenticate_sso_user(login_data.email, login_data.password)
        return res

    os.environ.setdefault("LOCAL_ADMIN_EMAIL", settings.ADMIN_EMAIL)
    os.environ.setdefault("LOCAL_ADMIN_PASSWORD", settings.ADMIN_PASSWORD)
    async with db_helper.get_db_connection() as db:
        user = await authenticate_local_user_async(db, login_data.email, login_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Email or Password",
        )
    return issue_local_login_response(user)


@router.get("/verify")
async def verify_token(user: dict = Depends(get_authenticated_user)):
    return {"status": "valid", "user": user}
