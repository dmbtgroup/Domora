"""One-time passes from belcentra.com to a condo, and signatures on the condos' calls back."""
import hashlib
import hmac
import secrets
import time

from flask import current_app
from itsdangerous import URLSafeTimedSerializer

SALT = "belcentra-handoff"
PASS_SECONDS = 60


def condo(slug):
    c = current_app.config["CONDOS"].get(slug)
    return dict(c, slug=slug) if c and c.get("key") and c.get("url") else None


def make_pass(account, slug, role="", condos=(), to=""):
    """A signed pass for one person, one condo, valid a minute, usable once (the condo keeps the nonce)."""
    c = condo(slug)
    data = {"email": account.email, "name": account.name, "aud": slug, "nonce": secrets.token_urlsafe(16),
            "admin": account.is_belcentra_admin, "lang": account.language or "",
            "two_step": bool(account.totp_enabled), "condos": list(condos), "to": to}
    token = URLSafeTimedSerializer(c["key"], salt=SALT).dumps(data)
    return c["url"].rstrip("/") + "/auth/handoff?pass=" + token


def check_signature(slug, body, timestamp, signature):
    """Calls from a condo: HMAC-SHA256 of '<timestamp>.<body>' with that condo's secret, within 5 minutes."""
    c = condo(slug)
    if not c or not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    expected = hmac.new(c["key"].encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def post_to_condo(slug, path, payload):
    """A signed call from belcentra.com to a condo (HMAC-SHA256 of 'to-condo.<timestamp>.<body>' with its secret).
    True when the condo accepted it; False if it couldn't be reached (it catches up on its next update)."""
    import json
    import urllib.request
    c = condo(slug)
    if not c:
        return False
    body = json.dumps(payload).encode()
    ts = str(int(time.time()))
    sig = hmac.new(c["key"].encode(), f"to-condo.{ts}.".encode() + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(c["url"].rstrip("/") + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Belcentra-Time": ts, "X-Belcentra-Signature": sig})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return resp.status == 200
    except Exception:
        current_app.logger.warning("Could not reach %s for %s", slug, path)
        return False
