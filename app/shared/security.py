import base64
import hashlib
import hmac
import json
import secrets
import time
from collections import OrderedDict
from threading import Lock
from typing import Any, Dict, Optional

try:
    from jose import jwt as jose_jwt  # type: ignore
except ImportError:
    jose_jwt = None

try:
    from passlib.hash import sha256_crypt, bcrypt as passlib_bcrypt  # type: ignore
except ImportError:
    sha256_crypt = None
    passlib_bcrypt = None


_SECRET_CACHE: "OrderedDict[str, tuple[bool, float]]" = OrderedDict()
_CACHE_LOCK = Lock()
_MAX_CACHE_ENTRIES = 2048
_CACHE_TTL_SECONDS = 60.0


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def hash_password(password: str) -> str:
    """Hash a password using stdlib PBKDF2-SHA256 (works across every venv)."""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000)
    return f"pbkdf2_sha256$200000${salt}${dk.hex()}"


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify password against pbkdf2_sha256, passlib sha256_crypt, or bcrypt."""
    if not plain_password or not hashed_password:
        return False
    if hashed_password.startswith("pbkdf2_sha256$"):
        try:
            _, iter_s, salt, digest_hex = hashed_password.split("$", 3)
            dk = hashlib.pbkdf2_hmac(
                "sha256",
                plain_password.encode("utf-8"),
                salt.encode("utf-8"),
                int(iter_s),
            )
            return hmac.compare_digest(dk.hex(), digest_hex)
        except Exception:
            return False
    if hashed_password.startswith("$5$") and sha256_crypt is not None:
        try:
            return sha256_crypt.verify(plain_password, hashed_password)
        except Exception:
            return False
    if hashed_password.startswith(("$2a$", "$2b$", "$2y$")) and passlib_bcrypt is not None:
        try:
            return passlib_bcrypt.verify(plain_password, hashed_password)
        except Exception:
            return False
    return False


def hash_api_secret(secret: str) -> str:
    """Hash an API secret for storage."""
    if sha256_crypt is not None:
        return sha256_crypt.hash(secret)
    return hash_password(secret)


def verify_api_secret_cached(plain_secret: str, stored_hash: str) -> bool:
    """Verify M2M API secret with a bounded 60s TTL cache to avoid repeated KDF CPU cost."""
    if not plain_secret or not stored_hash:
        return False
    digest = hashlib.sha256(f"{plain_secret}:{stored_hash}".encode("utf-8")).hexdigest()
    now = time.monotonic()

    with _CACHE_LOCK:
        entry = _SECRET_CACHE.get(digest)
        if entry is not None:
            ok, expires_at = entry
            if now < expires_at:
                _SECRET_CACHE.move_to_end(digest)
                return ok
            _SECRET_CACHE.pop(digest, None)

    ok = verify_password(plain_secret, stored_hash)

    with _CACHE_LOCK:
        _SECRET_CACHE[digest] = (ok, now + _CACHE_TTL_SECONDS)
        _SECRET_CACHE.move_to_end(digest)
        while len(_SECRET_CACHE) > _MAX_CACHE_ENTRIES:
            _SECRET_CACHE.popitem(last=False)
    return ok


def generate_api_key() -> str:
    return f"app_{secrets.token_hex(12)}"


def generate_api_secret() -> str:
    return secrets.token_urlsafe(32)[:40]


def generate_webhook_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(24)}"


def create_jwt_token(
    payload: Dict[str, Any],
    secret_key: str,
    expires_minutes: int = 480,
    algorithm: str = "HS256",
) -> str:
    data = dict(payload)
    now = int(time.time())
    data.setdefault("iat", now)
    data["exp"] = now + max(1, expires_minutes) * 60

    if jose_jwt is not None:
        return jose_jwt.encode(data, secret_key, algorithm=algorithm)

    header = _b64u_encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64u_encode(json.dumps(data, separators=(",", ":")).encode())
    signing_input = f"{header}.{body}".encode("ascii")
    sig = _b64u_encode(hmac.new(secret_key.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return f"{header}.{body}.{sig}"


def decode_jwt_token(
    token: str,
    secret_key: str,
    algorithms: Optional[list] = None,
) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    algs = algorithms or ["HS256"]

    if jose_jwt is not None:
        try:
            return jose_jwt.decode(token, secret_key, algorithms=algs)
        except Exception:
            return None

    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b, body_b, sig_b = parts
        signing_input = f"{header_b}.{body_b}".encode("ascii")
        expected_sig = _b64u_encode(
            hmac.new(secret_key.encode("utf-8"), signing_input, hashlib.sha256).digest()
        )
        if not hmac.compare_digest(sig_b, expected_sig):
            return None
        payload = json.loads(_b64u_decode(body_b).decode("utf-8"))
        exp = payload.get("exp")
        if exp is not None and int(time.time()) >= int(exp):
            return None
        return payload
    except Exception:
        return None

