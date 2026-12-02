"""Central sign-in at belcentra.com.

When CENTRAL_LOGIN is on, people sign in once at belcentra.com and arrive here with a one-time pass
(/auth/handoff). This condo keeps belcentra.com current: after any change to accounts or board positions,
and from the regular cron, it sends its complete list of sign-ins (email, name, role, board, active) in one
signed call. belcentra.com never sees condo data. Settings: CENTRAL_LOGIN, CONDO_SLUG, BELCENTRA_KEY
(shared with belcentra.com), ACCOUNTS_URL.
"""
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request

from flask import current_app, g, has_app_context
from sqlalchemy import event

from .extensions import db

PASS_SALT = "belcentra-handoff"


def configured(app=None):
    cfg = (app or current_app).config
    return bool(cfg.get("BELCENTRA_KEY") and cfg.get("CONDO_SLUG") and not cfg.get("DEMO"))


def enabled(app=None):
    """Sign-in goes through belcentra.com (otherwise the condo's own sign-in page is used)."""
    return configured(app) and bool((app or current_app).config.get("CENTRAL_LOGIN"))


def _call(path, payload):
    cfg = current_app.config
    body, ts = json.dumps(payload).encode(), str(int(time.time()))
    sig = hmac.new(cfg["BELCENTRA_KEY"].encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(cfg["ACCOUNTS_URL"].rstrip("/") + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Belcentra-Condo": cfg["CONDO_SLUG"],
        "X-Belcentra-Time": ts, "X-Belcentra-Signature": sig})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except Exception:
        current_app.logger.exception("Call to belcentra.com %s failed", path)
        return None, {}


def members(with_passwords=()):
    """Everyone with a sign-in here, as belcentra.com needs them."""
    from .models import User
    out = []
    for u in db.session.scalars(db.select(User).order_by(User.id)):
        item = {"email": u.email.lower(), "name": u.name, "role": str(u.role_label), "board": bool(u.is_admin),
                "active": bool(u.active)}
        if with_passwords == "all" or u.email.lower() in with_passwords:
            item.update(password_hash=u.password_hash, must_change=bool(u.must_change_password))
        out.append(item)
    return out


SECTIONS = ("maintenance", "partners", "votes", "announcements", "documents", "insurance", "reimbursements", "amenities")
NAV_SECTIONS = {"projects": "maintenance", "vote": "votes", "notices": "announcements", "documents": "documents",
                "reimburse": "reimbursements", "amenities": "amenities"}  # menu item -> section


def sections_off():
    """Sections the Belcentra admin turned off for this condo (they disappear from the menu and stop opening)."""
    from .models import Setting
    return set(Setting.get("sections_off") or []) & set(SECTIONS)


def save_sections_off(off):
    from .models import Setting
    off = sorted(set(off or []) & set(SECTIONS))
    if off != sorted(Setting.get("sections_off") or []):
        Setting.put("sections_off", off)
        db.session.commit()


def stats():
    """Counts only (never names), for the Belcentra admin page."""
    from .models import Owner, Unit, User
    count = lambda q: db.session.scalar(db.select(db.func.count()).select_from(q.subquery()))
    return {"units": count(db.select(Unit.id)),
            "owners": count(db.select(Owner.id).where(Owner.role == "owner")),
            "tenants": count(db.select(Owner.id).where(Owner.role == "tenant")),
            "users": count(db.select(User.id).where(User.active.is_(True), User.password_hash != "!central"))}


def push_members(with_passwords=(), renames=()):
    """Send the full list (and any email changes, so people keep their account). Returns how many
    belcentra.com recorded, or None if it couldn't be reached."""
    if not configured():
        return None
    status, data = _call("/api/members/sync", {"members": members(with_passwords), "stats": stats(),
                                               "renames": [{"from": a, "to": b} for a, b in renames]})
    if status != 200:
        return None
    if isinstance(data.get("sections_off"), list):
        save_sections_off(data["sections_off"])
    need = set(data.get("need_passwords") or ()) - (set() if with_passwords == "all" else set(with_passwords))
    if need:  # belcentra.com has no password yet for these: send their current ones, once
        status, data = _call("/api/members/sync", {"members": members(need)})
        if status != 200:
            return None
    return data.get("members")


def set_password(user):
    """The board (re)set someone's password here: pass it on. False when belcentra.com refuses because the
    person also uses other condos (they reset it themselves at belcentra.com)."""
    if not configured():
        return True
    status, _ = _call("/api/password", {"email": user.email.lower(), "password_hash": user.password_hash,
                                        "must_change": bool(user.must_change_password)})
    return status != 409


def send_password_email(user):
    """Ask belcentra.com to email this person a link to choose a new password (like "Forgot password?").
    Returns "sent", "recent" (one already went out a few minutes ago) or "failed"."""
    status, data = _call("/api/reset-link", {"email": user.email.lower()})
    if status == 200:
        return "sent"
    return "recent" if status == 429 and data.get("reason") == "recent" else "failed"


# --- push after any change to accounts or board positions ---------------------------------------------------

def _before_flush(session, _ctx, _instances):
    if not has_app_context():
        return
    from .models import Owner, User
    touched = [o for o in (*session.new, *session.dirty, *session.deleted) if isinstance(o, (User, Owner))]
    if touched:
        g.central_changed = True
        g.setdefault("central_new_users", set()).update(
            o.email.lower() for o in session.new if isinstance(o, User) and o.email)
        from sqlalchemy import inspect
        for o in session.dirty:
            if isinstance(o, User):
                hist = inspect(o).attrs.email.history
                if hist.deleted and hist.added and hist.deleted[0] and hist.added[0]:
                    g.setdefault("central_renames", []).append((hist.deleted[0].lower(), hist.added[0].lower()))


def _after_request(response):
    if g.pop("central_changed", False) and configured():
        push_members(with_passwords=g.pop("central_new_users", set()), renames=g.pop("central_renames", []))
    return response


def check_from_belcentra(body, timestamp, signature):
    """A call from belcentra.com: HMAC-SHA256 of 'to-condo.<timestamp>.<body>' with the shared key, within 5 minutes."""
    key = current_app.config.get("BELCENTRA_KEY")
    if not configured() or not key or not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    expected = hmac.new(key.encode(), f"to-condo.{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _section_gate():
    from flask import abort, request
    if request.blueprint in SECTIONS and has_app_context() and request.blueprint in sections_off():
        abort(404)


def init_app(app):
    app.before_request(_section_gate)
    app.jinja_env.tests["section_on"] = lambda item: NAV_SECTIONS.get(item[0]) not in sections_off()
    app.jinja_env.globals["section_on"] = lambda key: key not in sections_off()
    if not event.contains(db.session, "before_flush", _before_flush):
        event.listen(db.session, "before_flush", _before_flush)
    app.after_request(_after_request)
