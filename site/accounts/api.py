"""Condos keep belcentra.com up to date: who has a sign-in there, their role, and password changes."""
import json

from flask import Blueprint, abort, jsonify, request

from .handoff import check_signature
from .models import Account, CondoInfo, Membership, db, record, utcnow

bp = Blueprint("api", __name__, url_prefix="/api")


def _payload():
    slug = request.headers.get("X-Belcentra-Condo", "")
    if not check_signature(slug, request.get_data(), request.headers.get("X-Belcentra-Time", ""),
                           request.headers.get("X-Belcentra-Signature", "")):
        abort(403)
    try:
        return slug, json.loads(request.get_data() or b"{}")
    except ValueError:
        abort(400)


def _account(email, name="", created=None):
    email = (email or "").strip().lower()
    if "@" not in email:
        abort(400)
    acc = db.session.scalar(db.select(Account).where(Account.email == email))
    if acc is None:
        acc = Account(email=email, name=name or email)
        db.session.add(acc)
        if created is not None:
            created.append(acc)
    return acc


def _apply_renames(slug, renames):
    """The board changed someone's email: keep the same account (password, two-step) under the new address.
    Only for people who use this condo alone: one board must not move a sign-in that opens other buildings."""
    for r in renames:
        old, new = ((r.get(k) or "").strip().lower() for k in ("from", "to"))
        if not old or "@" not in new or old == new:
            continue
        acc = db.session.scalar(db.select(Account).where(Account.email == old))
        if (acc is None or not any(m.condo == slug for m in acc.memberships)
                or any(m.condo != slug and m.active for m in acc.memberships)
                or db.session.scalar(db.select(Account.id).where(Account.email == new)) is not None):
            continue
        acc.email = new
        record("email-changed", acc, f"by {slug}")
    db.session.flush()


@bp.post("/members/sync")
def sync_members():
    """The calling condo's complete list of sign-ins. Everyone listed gets an account (created if new) and
    their place in this condo; anyone this condo no longer lists loses access to it. Password hashes, when
    sent, only fill in accounts that don't have a password yet (first move to central sign-in)."""
    slug, data = _payload()
    _apply_renames(slug, data.get("renames") or [])
    from .welcome import send_welcome, waiting_ids
    # A condo's very first list moves people who already had a sign-in there: no welcome emails for them.
    first_list = db.session.scalar(db.select(Membership.id).where(Membership.condo == slug).limit(1)) is None
    created = []
    waiting = waiting_ids()  # sent a welcome link: they choose their own password
    listed = {}
    for item in data.get("members", []):
        acc = _account(item.get("email"), item.get("name"), created)
        if item.get("name"):
            acc.name = item["name"]
        if item.get("password_hash") and not acc.password_hash and acc.id not in waiting:
            acc.password_hash = item["password_hash"]
            acc.must_change_password = bool(item.get("must_change"))
        m = next((m for m in acc.memberships if m.condo == slug), None)
        if m is None:
            m = Membership(condo=slug)
            acc.memberships.append(m)
        m.role, m.board, m.active = (item.get("role") or "")[:80], bool(item.get("board")), bool(item.get("active", True))
        listed[acc.email] = m
    db.session.flush()
    for m in db.session.scalars(db.select(Membership).where(Membership.condo == slug)):
        if m.account.email not in listed and m.active:
            m.active = False
    record("member-sync", None, f"{slug}: {len(listed)} listed")
    info = db.session.get(CondoInfo, slug) or CondoInfo(slug=slug, sections_off=[])
    db.session.add(info)
    stats = data.get("stats") or {}
    for key in ("units", "owners", "tenants", "users"):  # counts only, never names
        if isinstance(stats.get(key), int):
            setattr(info, key, stats[key])
    if stats:
        info.counted_at = utcnow()
    db.session.commit()
    # New people (after a condo's first list) get a welcome email with a link to choose their own password.
    if not first_list:
        from .handoff import condo as condo_info
        condo_name = (condo_info(slug) or {}).get("name", slug)
        for acc in created:
            m = listed.get(acc.email)
            if m is not None and m.active and not acc.password_hash:
                send_welcome(acc, condo_name)
        db.session.commit()
    # Accounts still without a password: the condo sends those hashes once (first move to central sign-in),
    # except people who were sent a welcome link: they choose their own.
    waiting = waiting_ids()
    need = sorted(e for e, m in listed.items() if m.active and not m.account.password_hash and m.account.id not in waiting)
    return jsonify(ok=True, members=len(listed), need_passwords=need, sections_off=info.sections_off or [])


@bp.post("/password")
def password():
    """A condo's board (re)sets someone's password. Refused for people who also use other condos:
    one condo's board must not control a sign-in that opens other buildings. People change their own
    password on belcentra.com."""
    slug, data = _payload()
    acc = db.session.scalar(db.select(Account).where(Account.email == (data.get("email") or "").strip().lower()))
    if acc is None or not any(m.condo == slug for m in acc.memberships):
        abort(404)
    if any(m.condo != slug and m.active for m in acc.memberships):
        return jsonify(ok=False, reason="other_condos"), 409
    if not data.get("password_hash"):
        abort(400)
    acc.password_hash = data["password_hash"]
    acc.must_change_password = bool(data.get("must_change"))
    acc.failed_logins, acc.locked_until = 0, None
    record("password-set", acc, f"by {slug}")
    db.session.commit()
    return jsonify(ok=True)


@bp.post("/reset-link")
def reset_link():
    """A condo's board asks belcentra.com to email someone a link to choose a new password (like "Forgot
    password?"). Only for people who belong to that condo; the link goes to the person's own address."""
    from flask import current_app
    from .views import send_reset_email
    slug, data = _payload()
    acc = db.session.scalar(db.select(Account).where(Account.email == (data.get("email") or "").strip().lower()))
    if acc is None or not acc.active or not any(m.condo == slug and m.active for m in acc.memberships):
        abort(404)
    if not current_app.config.get("MAIL_ENABLED"):
        return jsonify(ok=False, reason="email_off"), 503
    result = send_reset_email(acc, by=slug)
    if result == "sent":
        return jsonify(ok=True)
    return jsonify(ok=False, reason=result), 429 if result == "recent" else 502
