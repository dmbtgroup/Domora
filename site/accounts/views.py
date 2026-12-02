import hashlib
import secrets
from datetime import timedelta
from functools import wraps

import pyotp
import segno
from flask import (Blueprint, abort, current_app, flash, redirect, render_template, request, session,
                   url_for)
from itsdangerous import BadSignature, URLSafeTimedSerializer

from . import t
from .handoff import condo, make_pass
from .mail import send
from .models import Account, TermsAcceptance, db, record, utcnow

bp = Blueprint("views", __name__)
MAX_FAILURES, LOCK_MINUTES = 5, 15
DEVICE_COOKIE, DEVICE_DAYS = "bc_device", 30
# Raise TERMS_VERSION whenever the terms or the privacy policy change: everyone accepts again at next sign-in.
TERMS_VERSION, TERMS_UPDATED = "2026-11-27", ("November 27, 2026", "27 novembre 2026")


# --- plumbing ----------------------------------------------------------------------------------------------

@bp.before_app_request
def _csrf():
    session.setdefault("csrf", secrets.token_urlsafe(24))
    if request.method == "POST" and request.blueprint in ("views", "admin"):
        if not secrets.compare_digest(request.form.get("csrf", ""), session["csrf"]):
            abort(400)


@bp.after_app_request
def _no_store(response):
    """Pages seen while signed in are never kept by the browser (Back after signing out shows nothing)."""
    if (session.get("account_id") or session.get("pending_id")) and request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


@bp.app_context_processor
def _globals():
    back = session.get("back")
    return {"csrf": session.get("csrf", ""), "me": _current(),
            "back_url": url_for("views.go", slug=back, to="/account") if back else url_for("views.condos")}


def _current():
    acc_id = session.get("account_id")
    acc = db.session.get(Account, acc_id) if acc_id else None
    return acc if acc and acc.active else None


def signed_in(view):
    @wraps(view)
    def wrapper(*a, **kw):
        if _current() is None:
            return redirect(url_for("views.sign_in", next=request.path))
        return view(*a, **kw)
    return wrapper


def _pending():
    acc_id = session.get("pending_id")
    return db.session.get(Account, acc_id) if acc_id else None


def _remember_back():
    """?back=<condo> on a security page: when done, return to that condo's profile page."""
    slug = request.args.get("back", "")
    if slug and slug in current_app.config["CONDOS"]:
        session["back"] = slug


def _back_url(default=None):
    slug = session.pop("back", None)
    if slug and slug in current_app.config["CONDOS"]:
        return url_for("views.go", slug=slug, to="/account")
    return default or url_for("views.condos")


def _device_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="belcentra-device")


def _device_mark(acc):
    # Tied to the current two-step key: a new key (or two-step turned off) forgets every saved device.
    return hashlib.sha256((acc.totp_secret or "").encode()).hexdigest()[:16]


def _device_saved(acc):
    try:
        data = _device_serializer().loads(request.cookies.get(DEVICE_COOKIE, ""), max_age=DEVICE_DAYS * 86400)
    except BadSignature:
        return False
    return data.get("id") == acc.id and secrets.compare_digest(data.get("k", ""), _device_mark(acc))


def _finish(acc, save_device=False):
    """Password (and code) accepted: open the session, then whatever is still required."""
    remember = session.get("remember", False)
    session.clear()
    session["csrf"] = secrets.token_urlsafe(24)
    session["account_id"] = acc.id
    session.permanent = remember
    acc.last_sign_in = utcnow()
    record("sign-in", acc)
    db.session.commit()
    if acc.needs_two_step and not acc.totp_enabled:
        response = redirect(url_for("views.two_step_setup"))
    elif acc.must_change_password:
        response = redirect(url_for("views.change_password"))
    else:
        response = redirect(url_for("views.condos"))
    if save_device:
        response.set_cookie(DEVICE_COOKIE, _device_serializer().dumps({"id": acc.id, "k": _device_mark(acc)}),
                            max_age=DEVICE_DAYS * 86400, secure=current_app.config["SESSION_COOKIE_SECURE"],
                            httponly=True, samesite="Lax")
    return response


# --- public pages --------------------------------------------------------------------------------------------

# Public pages: one address per language, so search engines index the English and the French separately.
PAGES = {  # page: (English path, French path)
    "home": ("/", "/fr/"), "pricing": ("/pricing", "/fr/tarifs"),
    "terms": ("/terms", "/fr/conditions"), "privacy": ("/privacy", "/fr/confidentialite"),
}
SEO = {
    "home": {
        "en": ("Condo management software in Québec and Canada | Belcentra",
               "Belcentra is the online portal for condo boards, owners and tenants: fees and payments, financial "
               "dashboards, repairs, notices and weighted votes, in English and French. 3 months free."),
        "fr": ("Logiciel de gestion de copropriété au Québec | Belcentra",
               "Belcentra est le portail en ligne des syndicats de copropriété, des copropriétaires et des locataires : "
               "frais et paiements, tableaux de bord financiers, réparations, avis et votes pondérés, en français et "
               "en anglais. 3 mois gratuits."),
    },
    "pricing": {
        "en": ("Pricing: condo management software from $14.25/month | Belcentra",
               "Simple pricing by building size: small, medium and large condos, users included, every feature, "
               "3 months free and launch prices locked for 12 months. Estimate what your building would pay."),
        "fr": ("Tarifs : logiciel de gestion de copropriété dès 14,25 $/mois | Belcentra",
               "Des prix simples selon la taille de l’immeuble : petite, moyenne et grande copropriété, utilisateurs "
               "inclus, toutes les fonctions, 3 mois gratuits et prix de lancement garantis 12 mois."),
    },
    "terms": {"en": ("Terms of use | Belcentra", "The terms of use of Belcentra, the condo management portal."),
              "fr": ("Conditions d’utilisation | Belcentra", "Les conditions d’utilisation de Belcentra, le portail de gestion de copropriété.")},
    "privacy": {"en": ("Privacy policy | Belcentra", "How Belcentra protects the personal information of condo owners, tenants and boards."),
                "fr": ("Politique de confidentialité | Belcentra", "Comment Belcentra protège les renseignements personnels des copropriétaires, des locataires et des conseils.")},
}
SIZES = [("Small", "Petite", "14.25", 5), ("Medium", "Moyenne", "24.50", 10), ("Large", "Grande", "44.50", 20)]


def _public(page, lang, template, **extra):
    from flask import g
    g.page_lang = lang
    urls = {"en": PAGES[page][0], "fr": PAGES[page][1]}
    title, description = SEO[page][lang]
    link = {name: paths[1 if lang == "fr" else 0] for name, paths in PAGES.items()}
    return render_template(template, page=page, lang=lang, urls=urls, link=link,
                           seo={"title": title, "description": description},
                           site_url=current_app.config["PUBLIC_URL"].rstrip("/"), **extra)


def _software(lang):
    site = current_app.config["PUBLIC_URL"].rstrip("/")
    fr = lang == "fr"
    return {
        "@type": "SoftwareApplication", "name": "Belcentra", "applicationCategory": "BusinessApplication",
        "operatingSystem": "Web", "url": site + ("/fr/" if fr else "/"), "inLanguage": ["en-CA", "fr-CA"],
        "description": SEO["home"][lang][1],
        "offers": [{"@type": "Offer", "name": (f if fr else e), "price": price, "priceCurrency": "CAD",
                    "url": site + ("/fr/tarifs" if fr else "/pricing")} for e, f, price, _users in SIZES],
    }


@bp.get("/")
def home():
    return _home("en")


@bp.get("/fr/")
def home_fr():
    return _home("fr")


def _home(lang):
    site = current_app.config["PUBLIC_URL"].rstrip("/")
    structured = {"@context": "https://schema.org", "@graph": [
        {"@type": "Organization", "name": "Belcentra", "url": site + "/", "logo": site + "/logo.png",
         "email": "sales@belcentra.com", "telephone": "+1-647-873-9585", "areaServed": "CA"},
        _software(lang)]}
    return _public("home", lang, "home.html", structured=structured)


@bp.get("/pricing")
def pricing():
    return _pricing("en")


@bp.get("/fr/tarifs")
def pricing_fr():
    return _pricing("fr")


PRICING_FAQ = [  # (question, answer) in English and French, as on the page
    (("Which size is my condo?", "It depends on the number of units in your building. If it grows past its size, the next size applies from the following month."),
     ("Quelle taille pour ma copropriété?", "Elle dépend du nombre d’unités dans votre immeuble. Si ce nombre dépasse la taille choisie, la taille suivante s’applique à partir du mois suivant.")),
    (("What counts as a user?", "You only pay for the people who sign in. Anyone with their own sign-in (a board member, an owner, a tenant, your accountant) counts as one user. Owners you only keep in the directory, without an account, are free."),
     ("Qu’est-ce qu’un utilisateur?", "Vous payez seulement pour les personnes qui se connectent. Toute personne qui a sa propre connexion (un membre du conseil, un copropriétaire, un locataire, votre comptable) compte pour un utilisateur. Les copropriétaires seulement inscrits au répertoire, sans compte, sont gratuits.")),
    (("How long do launch prices last?", "There’s no deadline: the launch offer is open now. Once you sign up, your launch price is locked for 12 months from your sign-up date."),
     ("Combien de temps durent les prix de lancement?", "Il n’y a pas de date limite : l’offre de lancement est ouverte dès maintenant. Une fois inscrit, votre prix de lancement est garanti pendant 12 mois à partir de votre inscription.")),
    (("How does the free period work?", "Your first 3 months are free, with every feature. Billing starts in the fourth month, month to month, with no commitment."),
     ("Comment fonctionne la période gratuite?", "Vos 3 premiers mois sont gratuits, avec toutes les fonctions. La facturation commence au quatrième mois, au mois, sans engagement.")),
    (("Are taxes included?", "Prices are in Canadian dollars, before GST and QST. Taxes are added to your invoice."),
     ("Les taxes sont-elles incluses?", "Les prix sont en dollars canadiens, avant TPS et TVQ. Les taxes s’ajoutent à votre facture.")),
]


def _pricing(lang):
    i = 1 if lang == "fr" else 0
    structured = {"@context": "https://schema.org", "@graph": [
        _software(lang),
        {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": qa[i][0],
                                             "acceptedAnswer": {"@type": "Answer", "text": qa[i][1]}} for qa in PRICING_FAQ]}]}
    return _public("pricing", lang, "pricing.html", structured=structured, faq=[qa[i] for qa in PRICING_FAQ])


def _legal(doc, lang):
    return _public(doc, lang, "legal.html", doc=doc, updated_en=TERMS_UPDATED[0], updated_fr=TERMS_UPDATED[1])


@bp.get("/terms")
def terms():
    return _legal("terms", "en")


@bp.get("/fr/conditions")
def terms_fr():
    return _legal("terms", "fr")


@bp.get("/privacy")
def privacy():
    return _legal("privacy", "en")


@bp.get("/fr/confidentialite")
def privacy_fr():
    return _legal("privacy", "fr")


@bp.get("/robots.txt")
def robots():
    site = current_app.config["PUBLIC_URL"].rstrip("/")
    body = "\n".join(["User-agent: *", "Allow: /",
                      *[f"Disallow: {p}" for p in ("/sign-in", "/condos", "/go/", "/account/", "/two-step/", "/password/", "/welcome/",
                                                   "/terms/accept", "/signed-out", "/api/")],
                      f"Sitemap: {site}/sitemap.xml", ""])
    return current_app.response_class(body, mimetype="text/plain")


@bp.get("/sitemap.xml")
def sitemap():
    site = current_app.config["PUBLIC_URL"].rstrip("/")
    rows = []
    for en, fr in PAGES.values():
        alternates = (f'<xhtml:link rel="alternate" hreflang="en-CA" href="{site}{en}"/>'
                      f'<xhtml:link rel="alternate" hreflang="fr-CA" href="{site}{fr}"/>'
                      f'<xhtml:link rel="alternate" hreflang="x-default" href="{site}{en}"/>')
        rows += [f"<url><loc>{site}{path}</loc>{alternates}</url>" for path in (en, fr)]
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
            'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n' + "\n".join(rows) + "\n</urlset>\n")
    return current_app.response_class(body, mimetype="application/xml")


def _accepted_terms(acc):
    return db.session.scalar(db.select(TermsAcceptance.id).where(
        TermsAcceptance.account_id == acc.id, TermsAcceptance.version == TERMS_VERSION)) is not None


# --- sign-in -------------------------------------------------------------------------------------------------

@bp.route("/sign-in", methods=["GET", "POST"])
def sign_in():
    if _current():
        return redirect(url_for("views.condos"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        acc = db.session.scalar(db.select(Account).where(Account.email == email))
        now = utcnow()
        if acc and acc.locked_until and acc.locked_until > now:
            flash(t("Too many attempts. Try again in a few minutes.", "Trop de tentatives. Réessayez dans quelques minutes."), "error")
            return render_template("sign_in.html", email=email), 429
        if not acc or not acc.active or not acc.check_password(request.form.get("password", "")):
            if acc:
                acc.failed_logins += 1
                if acc.failed_logins >= MAX_FAILURES:
                    acc.locked_until, acc.failed_logins = now + timedelta(minutes=LOCK_MINUTES), 0
                    record("locked", acc)
                db.session.commit()
            flash(t("Invalid email or password.", "Courriel ou mot de passe invalide."), "error")
            return render_template("sign_in.html", email=email), 400
        acc.failed_logins, acc.locked_until = 0, None
        db.session.commit()
        session.clear()
        session["csrf"] = secrets.token_urlsafe(24)
        session["remember"] = bool(request.form.get("remember"))
        if acc.totp_enabled and not _device_saved(acc):
            session["pending_id"] = acc.id
            return redirect(url_for("views.sign_in_code"))
        return _finish(acc)
    return render_template("sign_in.html", email="")


@bp.route("/sign-in/code", methods=["GET", "POST"])
def sign_in_code():
    acc = _pending()
    if acc is None:
        return redirect(url_for("views.sign_in"))
    if request.method == "POST":
        code = request.form.get("code", "").replace(" ", "")
        ok = (code.isdigit() and pyotp.TOTP(acc.totp_secret).verify(code, valid_window=1)) or acc.use_recovery_code(code)
        if ok:
            return _finish(acc, save_device=bool(request.form.get("save_device")))
        acc.failed_logins += 1
        if acc.failed_logins >= MAX_FAILURES:
            acc.locked_until, acc.failed_logins = utcnow() + timedelta(minutes=LOCK_MINUTES), 0
            session.clear()
            record("locked", acc)
            db.session.commit()
            flash(t("Too many attempts. Try again in a few minutes.", "Trop de tentatives. Réessayez dans quelques minutes."), "error")
            return redirect(url_for("views.sign_in"))
        db.session.commit()
        flash(t("That code didn't work. Try the newest one.", "Ce code n’a pas fonctionné. Essayez le plus récent."), "error")
    return render_template("code.html")


@bp.route("/two-step/setup", methods=["GET", "POST"])
@signed_in
def two_step_setup():
    _remember_back()
    acc = _current()
    changing = acc.totp_enabled
    if changing and session.get("totp_change_until", 0) < utcnow().timestamp():
        return redirect(url_for("views.two_step_change"))  # replacing a key needs the password and a code first
    if request.method == "GET" or "totp_setup" not in session:
        session["totp_setup"] = pyotp.random_base32()  # a fresh key each time the page opens
    secret = session["totp_setup"]
    if request.method == "POST":
        if pyotp.TOTP(secret).verify(request.form.get("code", "").replace(" ", ""), valid_window=1):
            acc.totp_secret, acc.totp_enabled = secret, True
            codes = acc.new_recovery_codes()
            session.pop("totp_setup", None)
            session.pop("totp_change_until", None)
            record("two-step-changed" if changing else "two-step-on", acc)
            db.session.commit()
            return render_template("recovery_codes.html", codes=codes, next_url=_back_url())
        flash(t("That code didn't work. Check your phone's time and try the newest code.",
                "Ce code n’a pas fonctionné. Vérifiez l’heure de votre téléphone et essayez le plus récent."), "error")
    uri = pyotp.TOTP(secret).provisioning_uri(name=acc.email, issuer_name="Belcentra")
    qr = segno.make(uri, error="m").svg_inline(scale=5, dark="#2A211B", light="#ffffff", omitsize=True)
    key = " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)).lower()  # lowercase: no O/0 mix-up
    return render_template("two_step_setup.html", qr=qr, secret=key, required=acc.needs_two_step, changing=changing)


@bp.route("/two-step/change", methods=["GET", "POST"])
@signed_in
def two_step_change():
    """New phone or a key that may have been seen: confirm with the password and a current code, then scan a new one."""
    _remember_back()
    acc = _current()
    if not acc.totp_enabled:
        return redirect(url_for("views.two_step_setup"))
    if request.method == "POST":
        code = request.form.get("code", "").replace(" ", "")
        ok = acc.check_password(request.form.get("password", "")) and (
            (code.isdigit() and pyotp.TOTP(acc.totp_secret).verify(code, valid_window=1)) or acc.use_recovery_code(code))
        if ok:
            acc.failed_logins = 0
            db.session.commit()
            session["totp_change_until"] = utcnow().timestamp() + 600
            return redirect(url_for("views.two_step_setup"))
        acc.failed_logins += 1
        if acc.failed_logins >= MAX_FAILURES:
            acc.locked_until, acc.failed_logins = utcnow() + timedelta(minutes=LOCK_MINUTES), 0
            record("locked", acc)
            db.session.commit()
            session.clear()
            flash(t("Too many attempts. Try again in a few minutes.", "Trop de tentatives. Réessayez dans quelques minutes."), "error")
            return redirect(url_for("views.sign_in"))
        db.session.commit()
        flash(t("The password or the code is incorrect.", "Le mot de passe ou le code est incorrect."), "error")
    return render_template("two_step_change.html", purpose="change")


def _confirm_identity(acc):
    """Password and a current code (or a backup code). Counts failures like sign-in does."""
    code = request.form.get("code", "").replace(" ", "")
    ok = acc.check_password(request.form.get("password", "")) and (
        (code.isdigit() and pyotp.TOTP(acc.totp_secret).verify(code, valid_window=1)) or acc.use_recovery_code(code))
    acc.failed_logins = 0 if ok else acc.failed_logins + 1
    db.session.commit()
    return ok


@bp.route("/two-step/codes", methods=["GET", "POST"])
@signed_in
def two_step_codes():
    """A fresh set of backup codes (the old ones stop working)."""
    _remember_back()
    acc = _current()
    if not acc.totp_enabled:
        return redirect(url_for("views.two_step_setup"))
    if request.method == "POST":
        if _confirm_identity(acc):
            codes = acc.new_recovery_codes()
            record("backup-codes-renewed", acc)
            db.session.commit()
            return render_template("recovery_codes.html", codes=codes, renewed=True, next_url=_back_url())
        if acc.failed_logins >= MAX_FAILURES:
            acc.locked_until, acc.failed_logins = utcnow() + timedelta(minutes=LOCK_MINUTES), 0
            record("locked", acc)
            db.session.commit()
            session.clear()
            flash(t("Too many attempts. Try again in a few minutes.", "Trop de tentatives. Réessayez dans quelques minutes."), "error")
            return redirect(url_for("views.sign_in"))
        flash(t("The password or the code is incorrect.", "Le mot de passe ou le code est incorrect."), "error")
    return render_template("two_step_change.html", purpose="codes")


def _end_session(from_condo=""):
    """Sign out here, then pass through every condo opened in this session so none stays signed in."""
    acc = _current()
    if acc:
        record("sign-out", acc, f"from {from_condo}" if from_condo else None)
        db.session.commit()
    queue = [c for c in session.get("opened", []) if c != from_condo and condo(c)]
    session.clear()
    session["logout_queue"] = queue
    return redirect(url_for("views.signed_out_next"))


@bp.post("/sign-out")
def sign_out():
    return _end_session()


@bp.get("/signed-out")
def signed_out():
    """Where a condo sends people when they sign out there: end the Belcentra session and the other condos."""
    return _end_session(request.args.get("from", ""))


@bp.get("/signed-out/next")
def signed_out_next():
    queue = session.get("logout_queue") or []
    while queue:
        c = condo(queue.pop(0))
        session["logout_queue"] = queue
        if c:
            return redirect(c["url"].rstrip("/") + "/auth/end")
    session.pop("logout_queue", None)
    return redirect(url_for("views.home"))


# --- condos ----------------------------------------------------------------------------------------------------

def _gates(acc):
    """What must happen before opening a condo."""
    if acc.needs_two_step and not acc.totp_enabled:
        return redirect(url_for("views.two_step_setup"))
    if acc.must_change_password:
        return redirect(url_for("views.change_password"))
    if not _accepted_terms(acc):
        return redirect(url_for("views.accept_terms"))
    return None


@bp.route("/terms/accept", methods=["GET", "POST"])
@signed_in
def accept_terms():
    acc = _current()
    if _accepted_terms(acc):
        return redirect(url_for("views.condos"))
    if request.method == "POST":
        if request.form.get("accept"):
            ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
            db.session.add(TermsAcceptance(account_id=acc.id, version=TERMS_VERSION, ip=ip[:64]))
            record("terms-accepted", acc, TERMS_VERSION)
            db.session.commit()
            return redirect(url_for("views.condos"))
        flash(t("Tick the box to accept the terms and continue.", "Cochez la case pour accepter les conditions et continuer."), "error")
    returning = db.session.scalar(db.select(TermsAcceptance.id).where(TermsAcceptance.account_id == acc.id)) is not None
    return render_template("accept_terms.html", returning=returning)


def _choices(acc):
    """(slug, name, role) of the condos this person may open."""
    configured = current_app.config["CONDOS"]
    if acc.is_belcentra_admin:
        mine = {m.condo: m.role for m in acc.active_memberships()}
        return [(slug, c["name"], mine.get(slug) or "Belcentra") for slug, c in sorted(configured.items())]
    return [(m.condo, configured[m.condo]["name"], m.role) for m in acc.active_memberships() if m.condo in configured]


@bp.get("/condos")
@signed_in
def condos():
    acc = _current()
    gate = _gates(acc)
    if gate:
        return gate
    if acc.is_belcentra_admin:
        return redirect(url_for("admin.index"))
    choices = _choices(acc)
    if len(choices) == 1 and not request.args.get("all"):
        return redirect(url_for("views.go", slug=choices[0][0]))
    return render_template("condos.html", choices=choices)


@bp.get("/go/<slug>")
@signed_in
def go(slug):
    acc = _current()
    gate = _gates(acc)
    if gate:
        return gate
    allowed = {c[0]: c[2] for c in _choices(acc)}
    if slug not in allowed or condo(slug) is None:
        abort(403)
    record("handover", acc, slug)
    db.session.commit()
    session["opened"] = sorted(set(session.get("opened", [])) | {slug})  # signed out of all of them together
    to = request.args.get("to", "")
    to = to if to.startswith("/") and not to.startswith("//") else ""
    return redirect(make_pass(acc, slug, allowed[slug], condos=[[c[0], c[1]] for c in _choices(acc)][:50], to=to))


# --- passwords -------------------------------------------------------------------------------------------------

@bp.route("/account/password", methods=["GET", "POST"])
@signed_in
def change_password():
    _remember_back()
    acc = _current()
    if request.method == "POST":
        current, new, confirm = (request.form.get(k, "") for k in ("current", "new", "confirm"))
        if not acc.check_password(current):
            flash(t("Your current password is incorrect.", "Votre mot de passe actuel est incorrect."), "error")
        elif len(new) < 10:
            flash(t("Choose at least 10 characters.", "Choisissez au moins 10 caractères."), "error")
        elif new != confirm:
            flash(t("The two new passwords don't match.", "Les deux nouveaux mots de passe ne correspondent pas."), "error")
        elif new == current:
            flash(t("Choose a password different from the current one.", "Choisissez un mot de passe différent de l’actuel."), "error")
        else:
            acc.set_password(new)
            acc.must_change_password = False
            record("password-changed", acc)
            db.session.commit()
            send(acc.email, "Belcentra : votre mot de passe a été modifié · Your password was changed",
                 "Votre mot de passe Belcentra vient d’être modifié. Si ce n’était pas vous, écrivez à support@belcentra.com.\n\n"
                 "Your Belcentra password was just changed. If it wasn't you, contact support@belcentra.com.")
            flash(t("Password changed.", "Mot de passe modifié."), "success")
            return redirect(_back_url())
    return render_template("change_password.html", forced=acc.must_change_password)


def _reset_serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="belcentra-reset")


RESET_EVERY_MINUTES = 5


def send_reset_email(acc, by=None):
    """A link to choose a new password, valid one hour, at most one every few minutes per account.
    Used by "Forgot password?" and by a condo's board. Returns "sent", "recent" or "failed"."""
    if _reset_sent_recently(acc):
        return "recent"
    # The token carries part of the current hash, so it stops working once used.
    token = _reset_serializer().dumps({"id": acc.id, "h": (acc.password_hash or "")[-12:]})
    from .welcome import send_reset
    sent = send_reset(acc, current_app.config["PUBLIC_URL"].rstrip("/") + url_for("views.reset", token=token))
    if sent:  # a failed attempt must not block a retry
        record("reset-requested", acc, f"by {by}" if by else None)
        db.session.commit()
    return "sent" if sent else "failed"


def _reset_sent_recently(acc):
    """At most one reset email per account every few minutes: nobody can flood someone's inbox."""
    from .models import Event
    since = utcnow() - timedelta(minutes=RESET_EVERY_MINUTES)
    return db.session.scalar(db.select(Event.id).where(Event.kind == "reset-requested", Event.account_id == acc.id,
                                                       Event.at >= since).limit(1)) is not None


@bp.route("/password/forgot", methods=["GET", "POST"])
def forgot():
    if not current_app.config.get("MAIL_ENABLED"):
        return render_template("forgot.html", mail_off=True)
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        acc = db.session.scalar(db.select(Account).where(Account.email == email))
        if acc and acc.active:
            send_reset_email(acc)
        flash(t("If that email has a Belcentra account, we've sent a link to reset the password.",
                "Si ce courriel a un compte Belcentra, nous avons envoyé un lien pour réinitialiser le mot de passe."), "info")
        return redirect(url_for("views.sign_in"))
    return render_template("forgot.html")


@bp.route("/welcome/<token>", methods=["GET", "POST"])
def welcome(token):
    """From the welcome email: a new person chooses their own password (the link works once, for 7 days)."""
    from .welcome import WELCOME_DAYS, serializer
    try:
        data = serializer().loads(token, max_age=WELCOME_DAYS * 86400)
    except BadSignature:
        data = None
    acc = db.session.get(Account, data["id"]) if data else None
    if acc is None or not acc.active or (acc.password_hash or "")[-12:] != data["h"]:
        flash(t("That link has expired or was already used. Use “Forgot password?” to get a new one.",
                "Ce lien a expiré ou a déjà servi. Utilisez « Mot de passe oublié? » pour en recevoir un nouveau."), "error")
        return redirect(url_for("views.sign_in"))
    if request.method == "POST":
        new, confirm = request.form.get("new", ""), request.form.get("confirm", "")
        if len(new) < 10:
            flash(t("Choose at least 10 characters.", "Choisissez au moins 10 caractères."), "error")
        elif new != confirm:
            flash(t("The two passwords don't match.", "Les deux mots de passe ne correspondent pas."), "error")
        else:
            acc.set_password(new)
            acc.must_change_password, acc.failed_logins, acc.locked_until = False, 0, None
            record("welcome-password-set", acc)
            db.session.commit()
            flash(t("Your password is saved. Sign in to open your condo.", "Votre mot de passe est enregistré. Connectez-vous pour ouvrir votre copropriété."), "success")
            return redirect(url_for("views.sign_in"))
    return render_template("welcome.html", person=acc)


@bp.route("/password/reset/<token>", methods=["GET", "POST"])
def reset(token):
    try:
        data = _reset_serializer().loads(token, max_age=3600)
    except BadSignature:
        data = None
    acc = db.session.get(Account, data["id"]) if data else None
    if acc is None or (acc.password_hash or "")[-12:] != data["h"]:
        flash(t("That link has expired. Ask for a new one.", "Ce lien a expiré. Demandez-en un nouveau."), "error")
        return redirect(url_for("views.forgot"))
    if request.method == "POST":
        new, confirm = request.form.get("new", ""), request.form.get("confirm", "")
        if len(new) < 10:
            flash(t("Choose at least 10 characters.", "Choisissez au moins 10 caractères."), "error")
        elif new != confirm:
            flash(t("The two passwords don't match.", "Les deux mots de passe ne correspondent pas."), "error")
        else:
            acc.set_password(new)
            acc.must_change_password, acc.failed_logins, acc.locked_until = False, 0, None
            record("password-reset", acc)
            db.session.commit()
            flash(t("Password changed. You can sign in now.", "Mot de passe modifié. Vous pouvez vous connecter."), "success")
            return redirect(url_for("views.sign_in"))
    return render_template("reset.html")
