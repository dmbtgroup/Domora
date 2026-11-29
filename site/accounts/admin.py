"""belcentra.com/admin: for admin@belcentra.com only. Every condo with its counts, its sections, and the history."""
from functools import wraps

from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for

from . import t
from .handoff import all_condos, condo, post_to_condo
from .models import Account, CondoInfo, Event, db, record
from .views import _current, _gates

bp = Blueprint("admin", __name__, url_prefix="/admin")

# Sections a condo can do without. Dashboard, Units, Directory and Accounting are always there.
SECTIONS = [
    ("maintenance", "Projects & maintenance", "Projets et entretien", "Requests, routine work, quotes", "Demandes, entretien régulier, soumissions"),
    ("partners", "Business partners", "Partenaires d’affaires", "Contractors and their ratings", "Entrepreneurs et leurs évaluations"),
    ("votes", "Votes", "Votes", "", ""),
    ("announcements", "Notices", "Avis", "", ""),
    ("documents", "Documents", "Documents", "", ""),
    ("insurance", "Insurance follow-up", "Suivi des assurances", "", ""),
    ("reimbursements", "Reimbursements", "Remboursements", "", ""),
    ("amenities", "Amenities", "Commodités", "Bookings for the gym, room…", "Réservations de la salle, du gym…"),
]
SECTION_KEYS = [s[0] for s in SECTIONS]
SIZES = [(15, "Small", "Petite", 5), (50, "Medium", "Moyenne", 10), (150, "Large", "Grande", 20)]

EVENTS = {  # kind: (English, French, group)
    "sign-in": ("Signed in", "Connexion", "sign-ins"), "sign-out": ("Signed out", "Déconnexion", "sign-ins"),
    "handover": ("Opened a condo from belcentra.com", "A ouvert une copropriété depuis belcentra.com", "sign-ins"),
    "locked": ("Locked after too many attempts", "Bloqué après trop de tentatives", "security"),
    "password-changed": ("Changed their password", "A changé son mot de passe", "security"),
    "password-set": ("Password set by the board", "Mot de passe défini par le conseil", "security"),
    "reset-requested": ("Asked for a password reset", "A demandé une réinitialisation", "security"),
    "two-step-on": ("Turned on two-step sign-in", "A activé la connexion en deux étapes", "security"),
    "two-step-changed": ("Changed authenticator", "A changé d’authentificateur", "security"),
    "backup-codes-renewed": ("Got new backup codes", "A obtenu de nouveaux codes de secours", "security"),
    "email-changed": ("Email changed by the board", "Courriel changé par le conseil", "security"),
    "terms-accepted": ("Accepted the terms of use", "A accepté les conditions d’utilisation", "sign-ins"),
    "member-sync": ("List of sign-ins updated", "Liste des connexions mise à jour", "condos"),
    "condo-created": ("Added a condo", "A ajouté une copropriété", "admin"),
    "condo-ready": ("Condo ready", "Copropriété prête", "condos"),
    "condo-setup-failed": ("Condo setup stopped", "Mise en place interrompue", "condos"),
    "condo-setup-retried": ("Restarted a condo setup", "A relancé une mise en place", "admin"),
    "section-on": ("Turned on a section", "A activé une section", "admin"),
    "section-off": ("Turned off a section", "A désactivé une section", "admin"),
}


def admin_only(view):
    """Anyone else gets "not found": the page doesn't reveal that it exists."""
    @wraps(view)
    def wrapper(*a, **kw):
        acc = _current()
        if acc is None or not acc.is_belcentra_admin:
            abort(404)
        gate = _gates(acc)  # password, two-step and terms come first
        if gate:
            return gate
        return view(*a, **kw)
    return wrapper


def size_of(units):
    for top, en, fr, included in SIZES:
        if units is not None and units <= top:
            return en, fr, included
    return ("Custom", "Sur mesure", None) if units else (None, None, None)


def _rows():
    from .models import Condo
    infos = {i.slug: i for i in db.session.scalars(db.select(CondoInfo))}
    added = {c.slug: c for c in db.session.scalars(db.select(Condo))}
    rows = []
    listed = all_condos(include_pending=True)
    for slug, c in sorted(listed.items(), key=lambda kv: kv[1].get("name", "").lower()):
        info = infos.get(slug)
        setup = added.get(slug)
        units = info.units if info and info.units is not None else (setup.units if setup else None)
        en, fr, included = size_of(units)
        extra = max(0, (info.users or 0) - included) if info and included is not None and info.users is not None else None
        rows.append({"slug": slug, "name": c.get("name", slug), "url": c.get("url", ""), "info": info, "units": units,
                     "size": (en, fr), "included": included, "extra": extra, "demo": bool(c.get("demo")),
                     "setup": setup if setup and setup.status != "ready" else None})
    return rows


@bp.get("/")
@admin_only
def index():
    rows = _rows()
    return render_template("admin/index.html", rows=rows,
                           users=sum((r["info"].users or 0) for r in rows if r["info"] and not r["demo"]))


@bp.get("/condo/<slug>")
@admin_only
def condo_page(slug):
    row = next((r for r in _rows() if r["slug"] == slug), None)
    if row is None:
        abort(404)
    events = _events(slug=slug, limit=8)
    from .newcondo import STEPS
    from flask import session
    shown = session.get("new_condo_password")
    password = session.pop("new_condo_password") if shown and shown.get("slug") == slug else None
    return render_template("admin/condo.html", row=row, sections=SECTIONS, setup_steps=STEPS, password=password,
                           off=set(row["info"].sections_off or []) if row["info"] else set(), events=events)


@bp.post("/condo/<slug>/sections")
@admin_only
def sections(slug):
    if condo(slug) is None:
        abort(404)
    info = db.session.get(CondoInfo, slug) or CondoInfo(slug=slug, sections_off=[])
    db.session.add(info)
    before = set(info.sections_off or [])
    off = sorted(k for k in SECTION_KEYS if not request.form.get(k))
    info.sections_off = off
    acc = _current()
    for key in sorted(set(off) - before):
        record("section-off", acc, f"{slug}: {key}")
    for key in sorted(before - set(off)):
        record("section-on", acc, f"{slug}: {key}")
    db.session.commit()
    if post_to_condo(slug, "/auth/sections", {"off": off}):
        flash(t("Sections saved.", "Sections enregistrées."), "success")
    else:  # the condo also picks them up on its next update (every few minutes)
        flash(t("Sections saved. The condo will apply them shortly.", "Sections enregistrées. La copropriété les appliquera sous peu."), "success")
    return redirect(url_for("admin.condo_page", slug=slug))


def _events(slug=None, group=None, limit=200):
    q = db.select(Event).order_by(Event.at.desc()).limit(limit * 3 if (slug or group) else limit)
    out = []
    names = {k: v.get("name", k) for k, v in all_condos().items()}
    for ev in db.session.scalars(q):
        en, fr, grp = EVENTS.get(ev.kind, (ev.kind, ev.kind, "other"))
        detail = ev.detail or ""
        condo_slug = next((s for s in names if detail == s or detail.startswith(s + ":") or detail.startswith(s + " ")
                           or detail.endswith(" " + s) or detail.endswith("by " + s)), None)
        if slug and condo_slug != slug:
            continue
        if group and grp != group:
            continue
        acc = db.session.get(Account, ev.account_id) if ev.account_id else None
        if acc is None:
            who = (names.get(condo_slug, condo_slug), names.get(condo_slug, condo_slug)) if condo_slug else ("—", "—")
        elif acc.is_belcentra_admin:
            who = (acc.email, acc.email)
        elif any(m.board and m.active for m in acc.memberships):
            who = ("A board member", "Un membre du conseil")
        else:
            who = ("A resident", "Un résident")
        section = detail.split(": ", 1)[1] if ": " in detail and grp == "admin" else None
        label = dict((s[0], (s[1], s[2])) for s in SECTIONS).get(section)
        out.append({"at": ev.at, "who": who, "what": (en + (f": {label[0]}" if label else ""), fr + (f" : {label[1]}" if label else "")),
                    "condo": names.get(condo_slug) if condo_slug else None})
        if len(out) >= limit:
            break
    return out


@bp.get("/history")
@admin_only
def history():
    slug = request.args.get("condo") or None
    group = request.args.get("events") or None
    return render_template("admin/history.html", events=_events(slug=slug, group=group),
                           condos=sorted((k, v.get("name", k)) for k, v in all_condos().items()),
                           slug=slug, group=group)


from . import newcondo  # noqa: E402,F401  (the "Add a condo" wizard and the setup job's calls)
