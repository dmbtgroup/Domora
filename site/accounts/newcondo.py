"""Adding a condo from the admin page: a four-step wizard, then the setup job on GitHub creates its database and
portal and reports each step to /api/provision. belcentra.com itself can only start that job."""
import hashlib
import hmac
import json
import re
import secrets
import time
import urllib.request

from flask import abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for

from . import t
from .admin import admin_only, bp, size_of
from .handoff import all_condos
from .models import Account, Condo, Membership, db, record, utcnow
from .views import _current

STEPS = [("Database created", "Base de données créée", "Its own database, separate from every other condo", "Sa propre base de données, séparée de toutes les autres"),
         ("Portal created", "Portail créé", "", ""),
         ("Web address", "Adresse web", "", ""),
         ("First publication of the portal", "Première publication du portail", "", ""),
         ("Linked to belcentra.com sign-in", "Relié à la connexion belcentra.com", "", ""),
         ("Board member’s account", "Compte du membre du conseil", "", "")]
WIZARD = [("condo", "The condo", "La copropriété"), ("address", "Web address", "Adresse web"),
          ("board", "Board member", "Membre du conseil"), ("review", "Review", "Vérification")]
SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,28}[a-z0-9])?$")
RESERVED = {"www", "admin", "api", "app", "mail", "email", "smtp", "demo", "belcentra", "support", "sales", "help", "blog",
            "status", "docs", "static", "cdn", "send", "rsend", "test", "staging", "preview", "dev", "fr", "en"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def slug_problem(slug):
    """(English, French) when the address can't be used, else None."""
    if not SLUG_RE.match(slug or "") or len(slug) < 2:
        return ("Use 2 to 30 lowercase letters, numbers or dashes (not at the start or end).",
                "Utilisez de 2 à 30 lettres minuscules, chiffres ou tirets (pas au début ni à la fin).")
    if slug in RESERVED or slug in all_condos(include_pending=True) or db.session.get(Condo, slug):
        return ("This address is already taken.", "Cette adresse est déjà prise.")
    return None


def _draft():
    return session.setdefault("new_condo", {})


@bp.get("/check-address")
@admin_only
def check_address():
    problem = slug_problem(request.args.get("slug", "").strip().lower()) or None
    en, fr = problem or ("Available", "Disponible")
    return jsonify(ok=problem is None, en=en, fr=fr)


@bp.route("/new", methods=["GET", "POST"])
@bp.route("/new/<step>", methods=["GET", "POST"])
@admin_only
def new(step="condo"):
    keys = [w[0] for w in WIZARD]
    if step not in keys:
        abort(404)
    if request.method == "GET" and step == "condo" and request.args.get("start"):
        session.pop("new_condo", None)
    draft = _draft()
    errors = {}
    if request.method == "POST":
        f = request.form
        if step == "condo":
            draft.update(name=f.get("name", "").strip()[:200], address=f.get("address", "").strip()[:300],
                         units=f.get("units", "").strip())
            if not draft["name"]:
                errors["name"] = t("Enter the condo’s name.", "Entrez le nom de la copropriété.")
            if not draft["units"].isdigit() or not 1 <= int(draft["units"]) <= 2000:
                errors["units"] = t("Enter the number of units.", "Entrez le nombre d’unités.")
        elif step == "address":
            draft.update(slug=f.get("slug", "").strip().lower(), language=f.get("language") if f.get("language") in ("en", "fr") else "fr")
            problem = slug_problem(draft["slug"])
            if problem:
                errors["slug"] = t(*problem)
        elif step == "board":
            draft.update(board_name=f.get("board_name", "").strip()[:200], board_email=f.get("board_email", "").strip().lower()[:255])
            if not draft["board_name"]:
                errors["board_name"] = t("Enter the person’s name.", "Entrez le nom de la personne.")
            if not EMAIL_RE.match(draft["board_email"]):
                errors["board_email"] = t("Enter a valid email.", "Entrez un courriel valide.")
        session.modified = True
        if not errors:
            nxt = keys[keys.index(step) + 1] if step != "review" else None
            if nxt:
                return redirect(url_for("admin.new", step=nxt))
            return _create(draft)
    # each step needs the ones before it
    needed = {"address": "name", "board": "slug", "review": "board_email"}
    if step in needed and not draft.get(needed[step]):
        return redirect(url_for("admin.new"))
    units = int(draft["units"]) if str(draft.get("units", "")).isdigit() else None
    return render_template("admin/new.html", step=step, steps=WIZARD, index=keys.index(step), draft=draft,
                           errors=errors, size=size_of(units), domain=current_app.config["CONDO_DOMAIN"])


def _create(draft):
    problem = slug_problem(draft.get("slug", ""))
    if problem or not all(draft.get(k) for k in ("name", "units", "board_name", "board_email")):
        flash(t(*problem) if problem else t("Something is missing.", "Il manque une information."), "error")
        return redirect(url_for("admin.new"))
    admin = _current()
    c = Condo(slug=draft["slug"], name=draft["name"], address=draft.get("address"), units=int(draft["units"]),
              language=draft.get("language", "fr"), key=secrets.token_urlsafe(32), board_name=draft["board_name"],
              board_email=draft["board_email"], status="setting-up", step=0)
    db.session.add(c)
    # The board member's Belcentra account: new people get a temporary password, shown once to the admin.
    acc = db.session.scalar(db.select(Account).where(Account.email == c.board_email))
    temp = None
    if acc is None:
        temp = "Belc-" + secrets.token_urlsafe(9).replace("-", "x").replace("_", "y")
        acc = Account(email=c.board_email, name=c.board_name, must_change_password=True)
        acc.set_password(temp)
        db.session.add(acc)
    acc.memberships.append(Membership(condo=c.slug, role="Administrator", board=True, active=True))
    record("condo-created", admin, f"{c.slug}: {c.name}")
    db.session.commit()
    session.pop("new_condo", None)
    session["new_condo_password"] = {"slug": c.slug, "email": c.board_email, "name": c.board_name, "password": temp}
    if not start_setup(c.slug):
        c.note = "not-started"
        db.session.commit()
    return redirect(url_for("admin.condo_page", slug=c.slug))


def start_setup(slug):
    """Start the setup job on GitHub (the token can do nothing else). False if it couldn't be started."""
    token = current_app.config["GITHUB_DISPATCH_TOKEN"]
    if not token:
        return False
    url = f"https://api.github.com/repos/{current_app.config['GITHUB_REPO']}/actions/workflows/new-condo.yml/dispatches"
    req = urllib.request.Request(url, method="POST", data=json.dumps({"ref": "master", "inputs": {"slug": slug}}).encode(),
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "Content-Type": "application/json", "User-Agent": "belcentra-admin"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status in (200, 204)
    except Exception:
        current_app.logger.exception("Could not start the setup job for %s", slug)
        return False


@bp.post("/condo/<slug>/retry")
@admin_only
def retry(slug):
    c = db.session.get(Condo, slug) or abort(404)
    if c.status == "ready":
        return redirect(url_for("admin.condo_page", slug=slug))
    c.status, c.note = "setting-up", None
    record("condo-setup-retried", _current(), slug)
    db.session.commit()
    if not start_setup(slug):
        c.note = "not-started"
        db.session.commit()
    return redirect(url_for("admin.condo_page", slug=slug))


# --- what the setup job calls ------------------------------------------------------------------------------------

def _provision_ok():
    """HMAC-SHA256 of 'provision.<timestamp>.<body>' with PROVISION_KEY, within 5 minutes."""
    key = current_app.config["PROVISION_KEY"]
    ts, sig = request.headers.get("X-Belcentra-Time", ""), request.headers.get("X-Belcentra-Signature", "")
    if not key or not ts or not sig:
        return False
    try:
        if abs(time.time() - int(ts)) > 300:
            return False
    except ValueError:
        return False
    expected = hmac.new(key.encode(), f"provision.{ts}.".encode() + request.get_data(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def provision_details(slug):
    if not _provision_ok():
        abort(403)
    c = db.session.get(Condo, slug) or abort(404)
    return jsonify(slug=c.slug, name=c.name, language=c.language, key=c.key, domain=f"{c.slug}.{current_app.config['CONDO_DOMAIN']}",
                   board_name=c.board_name, board_email=c.board_email,
                   accounts_url=current_app.config["PUBLIC_URL"].rstrip("/"))


def provision_step(slug):
    if not _provision_ok():
        abort(403)
    c = db.session.get(Condo, slug) or abort(404)
    data = request.get_json(silent=True) or {}
    step = int(data.get("step") or 0)
    if data.get("ok"):
        c.step = max(c.step, step)
        c.note = None
        if step >= len(STEPS):
            c.status = "ready"
            record("condo-ready", None, f"{slug}: ready")
    else:
        c.status, c.note = "failed", str(data.get("note") or "")[:300]
        c.step = max(c.step, step - 1)  # the steps before it are done
        record("condo-setup-failed", None, f"{slug}: step {step}")
    db.session.commit()
    return jsonify(ok=True)
