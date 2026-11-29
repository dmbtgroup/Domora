"""Belcentra accounts: who a person is and which condos they belong to. No condo data lives here."""
import secrets
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


ADMIN_EMAIL = "admin@belcentra.com"  # the one and only Belcentra administrator


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Account(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False, default="")
    password_hash = db.Column(db.String(400))
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    is_platform_admin = db.Column(db.Boolean, nullable=False, default=False)  # opens every condo
    totp_secret = db.Column(db.String(64))
    totp_enabled = db.Column(db.Boolean, nullable=False, default=False)
    recovery_codes = db.Column(db.Text)  # hashed, one per line
    failed_logins = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)
    language = db.Column(db.String(2))
    created_at = db.Column(db.DateTime, default=utcnow)
    last_sign_in = db.Column(db.DateTime)
    memberships = db.relationship("Membership", backref="account", cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return bool(self.password_hash) and check_password_hash(self.password_hash, password)

    @property
    def is_belcentra_admin(self):
        """Opens every condo and the admin pages. Only admin@belcentra.com, whatever else the database says."""
        return bool(self.is_platform_admin) and self.email == ADMIN_EMAIL

    @property
    def needs_two_step(self):
        """Required for anyone who manages a building: board members and the Belcentra administrator."""
        return self.is_belcentra_admin or any(m.active and m.board for m in self.memberships)

    def active_memberships(self):
        return sorted((m for m in self.memberships if m.active), key=lambda m: m.condo)

    def new_recovery_codes(self, count=10):
        codes = ["-".join(secrets.token_hex(2) for _ in range(2)) for _ in range(count)]
        self.recovery_codes = "\n".join(generate_password_hash(c) for c in codes)
        return codes

    def use_recovery_code(self, code):
        code = (code or "").strip().lower()
        hashes = [h for h in (self.recovery_codes or "").splitlines() if h]
        for h in hashes:
            if check_password_hash(h, code):
                hashes.remove(h)
                self.recovery_codes = "\n".join(hashes)
                return True
        return False


class Membership(db.Model):
    """One person's place in one condo, as that condo reports it."""
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("account.id"), nullable=False)
    condo = db.Column(db.String(60), nullable=False)  # slug, e.g. condo5077
    role = db.Column(db.String(80), nullable=False, default="")  # shown in the picker: President, Owner…
    board = db.Column(db.Boolean, nullable=False, default=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, default=utcnow, onupdate=utcnow)
    __table_args__ = (db.UniqueConstraint("account_id", "condo"),)


class Event(db.Model):
    """Sign-ins, handovers and changes, for the record."""
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, default=utcnow, index=True)
    account_id = db.Column(db.Integer, db.ForeignKey("account.id"))
    kind = db.Column(db.String(40), nullable=False)
    detail = db.Column(db.String(300))
    ip = db.Column(db.String(64))


class Condo(db.Model):
    """A condo added from the admin page (older ones come from the CONDOS setting). Its portal is created by the
    setup job on GitHub, which reports each step here."""
    slug = db.Column(db.String(40), primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    address = db.Column(db.String(300))
    units = db.Column(db.Integer)
    language = db.Column(db.String(2), nullable=False, default="fr")
    key = db.Column(db.String(100), nullable=False)  # shared with the condo's portal only
    board_name = db.Column(db.String(200))
    board_email = db.Column(db.String(255))
    status = db.Column(db.String(20), nullable=False, default="setting-up")  # setting-up, ready, failed
    step = db.Column(db.Integer, nullable=False, default=0)  # last step done (1 to 6)
    note = db.Column(db.String(300))
    created_at = db.Column(db.DateTime, default=utcnow)

    @property
    def url(self):
        from flask import current_app
        return f"https://{self.slug}.{current_app.config['CONDO_DOMAIN']}"


class CondoInfo(db.Model):
    """What the admin page shows about each condo: counts the condo sends (never names) and its sections."""
    slug = db.Column(db.String(40), primary_key=True)
    units = db.Column(db.Integer)
    owners = db.Column(db.Integer)
    tenants = db.Column(db.Integer)
    users = db.Column(db.Integer)  # people with their own sign-in
    sections_off = db.Column(db.JSON, nullable=False, default=list)
    counted_at = db.Column(db.DateTime)


class TermsAcceptance(db.Model):
    """Who accepted which version of the terms of use and privacy policy, and when (kept as proof)."""
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(db.Integer, db.ForeignKey("account.id", ondelete="CASCADE"), nullable=False, index=True)
    version = db.Column(db.String(20), nullable=False)
    accepted_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    ip = db.Column(db.String(64))
    __table_args__ = (db.UniqueConstraint("account_id", "version"),)


def record(kind, account=None, detail=None):
    from flask import has_request_context, request
    ip = (request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
          if has_request_context() else None)
    db.session.add(Event(kind=kind, account_id=account.id if account else None, detail=(detail or "")[:300], ip=ip))
