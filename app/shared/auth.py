import asyncio
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from threading import Lock
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlencode, urlparse

from fastapi import HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.orm import Session

try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(override=False)
except ImportError:
    pass

from .security import (
    create_jwt_token,
    decode_jwt_token,
    hash_password,
    verify_password,
)

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None


_SSO_TOKEN_CACHE: "OrderedDict[str, tuple[Dict[str, Any], float]]" = OrderedDict()
_SSO_CACHE_LOCK = Lock()
_SSO_TTL_SECONDS = 20.0
_SSO_MAX_CACHE = 1024


def get_auth_mode() -> str:
    mode = os.getenv("AUTH_MODE", "local").strip().lower()
    return mode if mode in {"sso", "local"} else "local"


def get_jwt_secret(fallback: str = "change-me-in-production") -> str:
    return (
        os.getenv("JWT_SECRET_KEY")
        or os.getenv("SECRET_KEY")
        or fallback
    )


def get_admin_seed_credentials() -> tuple[str, str]:
    email = (
        os.getenv("LOCAL_ADMIN_EMAIL")
        or os.getenv("DASHBOARD_EMAIL")
        or os.getenv("ADMIN_EMAIL")
        or "admin@svarp.org"
    ).strip().lower()
    password = (
        os.getenv("LOCAL_ADMIN_PASSWORD")
        or os.getenv("DASHBOARD_PASSWORD")
        or os.getenv("ADMIN_PASSWORD")
        or "admin@123"
    )
    return email, password


def ensure_local_users_table_sync(db: Session) -> None:
    """Create local_users table and seed initial admin user from env if table is empty."""
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS local_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL DEFAULT 'Administrator',
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'admin',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
    )
    row = db.execute(text("SELECT COUNT(*) FROM local_users")).scalar()
    if not row:
        email, password = get_admin_seed_credentials()
        db.execute(
            text(
                """
                INSERT INTO local_users (email, full_name, password_hash, role, is_active)
                VALUES (:email, :full_name, :password_hash, :role, 1)
                """
            ),
            {
                "email": email,
                "full_name": "Administrator",
                "password_hash": hash_password(password),
                "role": "admin",
            },
        )
    db.commit()


async def ensure_local_users_table_async(conn) -> None:
    """Async aiosqlite equivalent for local_users table creation & seeding."""
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS local_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL DEFAULT 'Administrator',
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'admin',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    async with conn.execute("SELECT COUNT(*) FROM local_users") as cur:
        row = await cur.fetchone()
    if not row or row[0] == 0:
        email, password = get_admin_seed_credentials()
        await conn.execute(
            """
            INSERT INTO local_users (email, full_name, password_hash, role, is_active)
            VALUES (?, ?, ?, ?, 1)
            """,
            (email, "Administrator", hash_password(password), "admin"),
        )
    await conn.commit()


def authenticate_local_user_sync(db: Session, email: str, password: str) -> Optional[Dict[str, Any]]:
    ensure_local_users_table_sync(db)
    row = db.execute(
        text(
            "SELECT id, email, full_name, password_hash, role, is_active FROM local_users WHERE lower(email) = :email"
        ),
        {"email": email.strip().lower()},
    ).fetchone()
    if not row:
        return None
    if not row[5]:
        return None
    if not verify_password(password, row[3]):
        return None
    return {
        "id": str(row[0]),
        "email": row[1],
        "full_name": row[2],
        "role": row[4],
        "roles": [row[4]],
        "auth_mode": "local",
    }


async def authenticate_local_user_async(conn, email: str, password: str) -> Optional[Dict[str, Any]]:
    await ensure_local_users_table_async(conn)
    async with conn.execute(
        "SELECT id, email, full_name, password_hash, role, is_active FROM local_users WHERE lower(email) = ?",
        (email.strip().lower(),),
    ) as cur:
        row = await cur.fetchone()
    if not row or not row[5]:
        return None
    if not verify_password(password, row[3]):
        return None
    return {
        "id": str(row[0]),
        "email": row[1],
        "full_name": row[2],
        "role": row[4],
        "roles": [row[4]],
        "auth_mode": "local",
    }


def _http_request_sync(method: str, url: str, headers: Dict[str, str], body: Optional[bytes] = None):
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8"))
        except Exception:
            detail = {"detail": exc.reason}
        return exc.code, detail


def _extract_error_detail(data: Any, fallback: str = "SSO authentication failed") -> str:
    if isinstance(data, dict):
        detail = data.get("detail")
    else:
        detail = data

    if isinstance(detail, str) and detail.strip():
        return detail.strip()
    if isinstance(detail, list):
        messages = []
        for item in detail:
            if isinstance(item, str) and item.strip():
                messages.append(item.strip())
            elif isinstance(item, dict):
                msg = item.get("msg") or item.get("message")
                if msg:
                    messages.append(str(msg))
        if messages:
            return "; ".join(messages)
    if isinstance(detail, dict):
        msg = detail.get("msg") or detail.get("message")
        if msg:
            return str(msg)
    return fallback


async def _http_request_async(
    method: str,
    url: str,
    headers: Dict[str, str],
    json_body: Optional[dict] = None,
    form_data: Optional[dict] = None,
):
    if httpx is not None:
        async with httpx.AsyncClient(timeout=8.0) as client:
            if method == "POST":
                if form_data is not None:
                    resp = await client.post(url, headers=headers, data=form_data)
                else:
                    resp = await client.post(url, headers=headers, json=json_body)
            else:
                resp = await client.get(url, headers=headers)
            try:
                data = resp.json()
            except Exception:
                data = {"detail": resp.text}
            return resp.status_code, data

    req_headers = dict(headers)
    if form_data is not None:
        body = urlencode(form_data).encode("utf-8")
        req_headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    else:
        body = None
    return await asyncio.to_thread(_http_request_sync, method, url, req_headers, body)


def _normalize_roles(user_obj: Dict[str, Any]) -> List[str]:
    raw_roles = user_obj.get("roles")
    if raw_roles is None:
        raw_role = user_obj.get("role")
        raw_roles = [raw_role] if raw_role else []
    roles: List[str] = []
    for r in raw_roles:
        name = r.get("name") if isinstance(r, dict) else r
        if name is not None and str(name).strip():
            roles.append(str(name).strip())
    return roles


def get_sso_required_roles() -> Optional[set[str]]:
    """Return lowercased required roles for SSO portal access (default {'admin'}).
    Set SSO_REQUIRED_ROLES=* to allow any authenticated SSO user.
    """
    raw = os.getenv("SSO_REQUIRED_ROLES", "admin").strip()
    if not raw or raw == "*":
        return None
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def _has_required_role(roles: List[str], required: Optional[set[str]]) -> bool:
    if not required:
        return True
    return any(r.lower() in required for r in roles)


async def authenticate_sso_user(email: str, password: str) -> Dict[str, Any]:
    base = os.getenv("PORTAL_USER_URL", "http://127.0.0.1:5004/api/v1").rstrip("/")
    api_key = os.getenv("PORTAL_USER_API_KEY", "")
    api_secret = os.getenv("PORTAL_USER_API_SECRET", "")
    headers = {"X-API-KEY": api_key, "X-API-SECRET": api_secret}
    status_code, data = await _http_request_async(
        "POST",
        f"{base}/external/login",
        headers,
        form_data={"username": email, "password": password},
    )
    if status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_extract_error_detail(data, "SSO authentication failed"),
        )
    token = data.get("access_token")
    user_info = data.get("user") or {}
    if not user_info.get("email"):
        _, me_data = await _http_request_async(
            "GET",
            f"{base}/external/get-user?email={quote(email, safe='')}",
            headers,
        )
        if isinstance(me_data, dict) and me_data.get("email"):
            user_info = me_data

    role_names = _normalize_roles(user_info)
    required_roles = get_sso_required_roles()
    if not _has_required_role(role_names, required_roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: administrator role required",
        )

    return {
        "access_token": token,
        "token_type": "bearer",
        "auth_mode": "sso",
        "user": {
            "id": str(user_info.get("id") or user_info.get("user_id") or ""),
            "email": user_info.get("email", email),
            "full_name": user_info.get("full_name") or email,
            "role": role_names[0] if role_names else "user",
            "roles": role_names,
            "auth_mode": "sso",
        },
    }


async def verify_sso_token(token: str) -> Optional[Dict[str, Any]]:
    required_roles = get_sso_required_roles()
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = time.monotonic()
    with _SSO_CACHE_LOCK:
        cached = _SSO_TOKEN_CACHE.get(digest)
        if cached is not None:
            user_obj, expires_at = cached
            if now < expires_at:
                _SSO_TOKEN_CACHE.move_to_end(digest)
                cached_roles = user_obj.get("roles") or []
                return user_obj if _has_required_role(cached_roles, required_roles) else None
            _SSO_TOKEN_CACHE.pop(digest, None)

    base = os.getenv("PORTAL_USER_URL", "http://127.0.0.1:5004/api/v1").rstrip("/")
    api_key = os.getenv("PORTAL_USER_API_KEY", "")
    api_secret = os.getenv("PORTAL_USER_API_SECRET", "")
    headers = {
        "X-API-KEY": api_key,
        "X-API-SECRET": api_secret,
        "Authorization": f"Bearer {token}",
    }
    status_code, data = await _http_request_async("GET", f"{base}/external/validate-token", headers)
    if status_code != 200 or not data.get("valid", True):
        return None
    user_data = data.get("user") or data
    role_names = _normalize_roles(user_data)
    if not _has_required_role(role_names, required_roles):
        return None

    normalized = {
        "id": str(user_data.get("id") or user_data.get("sub") or ""),
        "email": user_data.get("email") or user_data.get("sub") or "",
        "full_name": user_data.get("full_name") or user_data.get("email") or "User",
        "role": role_names[0] if role_names else "user",
        "roles": role_names,
        "auth_mode": "sso",
    }
    with _SSO_CACHE_LOCK:
        _SSO_TOKEN_CACHE[digest] = (normalized, now + _SSO_TTL_SECONDS)
        _SSO_TOKEN_CACHE.move_to_end(digest)
        while len(_SSO_TOKEN_CACHE) > _SSO_MAX_CACHE:
            _SSO_TOKEN_CACHE.popitem(last=False)
    return normalized


def issue_local_login_response(user: Dict[str, Any], secret_key: Optional[str] = None, expires_minutes: int = 480) -> Dict[str, Any]:
    key = secret_key or get_jwt_secret()
    token = create_jwt_token(
        {
            "sub": user["email"],
            "uid": user["id"],
            "full_name": user["full_name"],
            "role": user["role"],
            "roles": user.get("roles") or [user["role"]],
            "auth_mode": "local",
        },
        secret_key=key,
        expires_minutes=expires_minutes,
    )
    return {
        "access_token": token,
        "token_type": "bearer",
        "auth_mode": "local",
        "user": user,
    }


def decode_local_human_token(token: str, secret_key: Optional[str] = None) -> Optional[Dict[str, Any]]:
    payload = decode_jwt_token(token, secret_key or get_jwt_secret())
    if not payload:
        return None
    roles = payload.get("roles") or ([payload["role"]] if payload.get("role") else ["admin"])
    return {
        "id": str(payload.get("uid") or payload.get("sub") or ""),
        "email": payload.get("sub") or payload.get("email") or "",
        "full_name": payload.get("full_name") or payload.get("sub") or "Administrator",
        "role": roles[0] if roles else "admin",
        "roles": roles,
        "auth_mode": payload.get("auth_mode") or "local",
    }


def enforce_allowed_domains(request: Request, allowed_domains: Optional[str]) -> None:
    """Enforce per-app allowed_domains whitelist for M2M / browser-proxied calls."""
    if not allowed_domains or allowed_domains.strip() in {"*", ""}:
        return
    allowed = [d.strip().lower() for d in allowed_domains.split(",") if d.strip()]
    if "*" in allowed:
        return

    origin = request.headers.get("origin") or request.headers.get("referer") or ""
    if not origin:
        # Pure server-to-server M2M calls without Origin/Referer are permitted unless strict header required
        return

    host = urlparse(origin).hostname or ""
    host = host.lower()
    for rule in allowed:
        rule_host = urlparse(rule).hostname if "://" in rule else rule.split(":")[0]
        if not rule_host:
            continue
        if host == rule_host or (rule_host.startswith("*.") and host.endswith(rule_host[1:])):
            return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=f"Origin '{host}' is not in application allowed_domains",
    )

