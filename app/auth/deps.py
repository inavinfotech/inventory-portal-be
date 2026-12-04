from fastapi import Depends, HTTPException, Header, Request, status
from app.services.application_service import application_service
from app.core.config import settings
from app.shared.auth import (
    decode_local_human_token,
    enforce_allowed_domains,
    get_auth_mode,
    verify_sso_token,
)
from app.shared.security import verify_api_secret_cached
from typing import Optional


async def get_current_app(
    request: Request,
    x_api_key: str = Header(None),
    x_api_secret: str = Header(None),
):
    if not x_api_key or not x_api_secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key and Secret are required",
        )

    app = await application_service.get_application_by_api_key(x_api_key)
    if not app:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API Key",
        )

    if not verify_api_secret_cached(x_api_secret, app["api_secret"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API Secret",
        )

    enforce_allowed_domains(request, app.get("allowed_domains"))
    return app


async def _verify_human_bearer(authorization: Optional[str]) -> Optional[dict]:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    parts = authorization.split(" ", 1)
    if len(parts) < 2:
        return None
    token = parts[1].strip()

    if get_auth_mode() == "sso":
        return await verify_sso_token(token)

    local_user = decode_local_human_token(token)
    if local_user:
        return local_user

    from app.auth.security import decode_access_token
    payload = decode_access_token(token)
    if payload:
        return {
            "type": "user",
            "id": str(payload.get("sub")),
            "email": payload.get("sub"),
            "full_name": "Administrator",
            "role": "admin",
            "auth_mode": "local",
        }
    return None


async def require_human_auth(authorization: Optional[str] = Header(None)):
    user = await _verify_human_bearer(authorization)
    if user:
        return user
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Human administrator authentication required",
    )


async def verify_dashboard_auth(authorization: str = Header(None)):
    return await require_human_auth(authorization)


async def get_authenticated_user(
    request: Request,
    x_api_key: Optional[str] = Header(None),
    x_api_secret: Optional[str] = Header(None),
    authorization: Optional[str] = Header(None),
):
    user = await _verify_human_bearer(authorization)
    if user:
        return user

    if x_api_key and x_api_secret:
        return await get_current_app(request, x_api_key, x_api_secret)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required. Please login or provide a valid API Key/Token.",
    )

