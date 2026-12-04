import asyncio
import hashlib
import hmac
import json
import time
import urllib.request
from typing import Any, Dict

try:
    import httpx  # type: ignore
except ImportError:
    httpx = None


def sign_webhook_payload(secret: str, timestamp: str, body_bytes: bytes) -> str:
    signed_content = f"{timestamp}.".encode("utf-8") + body_bytes
    return hmac.new(secret.encode("utf-8"), signed_content, hashlib.sha256).hexdigest()


async def dispatch_webhook(
    url: str,
    webhook_secret: str,
    event_name: str,
    payload: Dict[str, Any],
    retries: int = 2,
) -> bool:
    """Send an HMAC-SHA256 signed webhook asynchronously with basic retry."""
    if not url:
        return False

    body = json.dumps({"event": event_name, "data": payload}, default=str).encode("utf-8")
    ts = str(int(time.time()))
    sig = sign_webhook_payload(webhook_secret or "", ts, body) if webhook_secret else ""
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Event": event_name,
        "X-Webhook-Timestamp": ts,
    }
    if sig:
        headers["X-Webhook-Signature"] = f"t={ts},v1={sig}"

    for attempt in range(retries + 1):
        try:
            if httpx is not None:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.post(url, content=body, headers=headers)
                    if 200 <= resp.status_code < 300:
                        return True
            else:
                def _post():
                    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
                    with urllib.request.urlopen(req, timeout=8.0) as r:
                        return 200 <= r.status < 300
                if await asyncio.to_thread(_post):
                    return True
        except Exception:
            pass
        if attempt < retries:
            await asyncio.sleep(0.5 * (attempt + 1))
    return False

