"""Welcome email for people a condo's board adds: a link to choose their own password (no password by email).

Sent when a condo's member list brings someone new to Belcentra (not on a condo's very first list, which moves
people who already had a sign-in there). The link works once, for 7 days; "Forgot password?" sends a new one.
"""
from html import escape

from flask import current_app, url_for
from itsdangerous import URLSafeTimedSerializer

from .mail import send
from .models import Event, db, record

WELCOME_DAYS = 7


def serializer():
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="belcentra-welcome")


def link(acc):
    # Tied to the current password (none yet): it stops working once a password is chosen.
    token = serializer().dumps({"id": acc.id, "h": (acc.password_hash or "")[-12:]})
    return current_app.config["PUBLIC_URL"].rstrip("/") + url_for("views.welcome", token=token)


def waiting_ids():
    """Accounts sent a welcome email and still without a password: the condo must not fill one in for them."""
    return {e.account_id for e in db.session.scalars(
        db.select(Event).where(Event.kind == "welcome-sent", Event.detail == "sent"))}


def send_welcome(acc, condo_name):
    url = link(acc)
    name = acc.name or acc.email
    subject = f"Bienvenue sur Belcentra · Welcome to Belcentra: {condo_name}"
    text = (f"Bonjour {name},\n\n"
            f"Votre accès au portail de {condo_name} est prêt. Pour commencer, choisissez votre mot de passe :\n{url}\n\n"
            f"Ce lien fonctionne une fois, pendant {WELCOME_DAYS} jours. Votre identifiant : {acc.email}\n"
            "Ensuite, connectez-vous à https://belcentra.com.\n\n"
            "----\n\n"
            f"Hello {name},\n\n"
            f"Your access to the {condo_name} portal is ready. To start, choose your password:\n{url}\n\n"
            f"This link works once, for {WELCOME_DAYS} days. Your sign-in: {acc.email}\n"
            "Then sign in at https://belcentra.com.\n\n"
            "----\n"
            "Si vous n’attendiez pas ce courriel, ignorez-le. · If you weren’t expecting this email, ignore it.\n"
            "Belcentra · support@belcentra.com")
    e = {k: escape(v) for k, v in {"name": name, "condo": condo_name, "email": acc.email, "url": url}.items()}
    button = (f'<a href="{e["url"]}" style="display:inline-block;background:#C94F1D;color:#ffffff;text-decoration:none;'
              'font-weight:700;padding:12px 22px;border-radius:10px">{label}</a>')
    block = ('<p style="margin:0 0 12px">{hello}</p><p style="margin:0 0 16px">{ready}</p><p style="margin:0 0 16px">{button}</p>'
             '<p style="margin:0 0 4px;color:#7A6D61;font-size:14px">{once}</p>'
             '<p style="margin:0;color:#7A6D61;font-size:14px">{then}</p>')
    fr = block.format(hello=f"Bonjour {e['name']},", ready=f"Votre accès au portail de <b>{e['condo']}</b> est prêt. Pour commencer, choisissez votre mot de passe.",
                      button=button.format(label="Choisir mon mot de passe"),
                      once=f"Ce lien fonctionne une fois, pendant {WELCOME_DAYS} jours. Votre identifiant : {e['email']}",
                      then='Ensuite, connectez-vous à <a href="https://belcentra.com" style="color:#C94F1D">belcentra.com</a>.')
    en = block.format(hello=f"Hello {e['name']},", ready=f"Your access to the <b>{e['condo']}</b> portal is ready. To start, choose your password.",
                      button=button.format(label="Choose my password"),
                      once=f"This link works once, for {WELCOME_DAYS} days. Your sign-in: {e['email']}",
                      then='Then sign in at <a href="https://belcentra.com" style="color:#C94F1D">belcentra.com</a>.')
    html = ('<div style="background:#FAF7F2;padding:24px 12px;font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;color:#2A211B;font-size:16px;line-height:1.5">'
            '<div style="max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #ECE3D6;border-radius:14px;padding:28px">'
            '<p style="margin:0 0 20px;letter-spacing:.16em;font-weight:800;color:#6E5320">BELCENTRA</p>'
            f'{fr}<hr style="border:0;border-top:1px solid #ECE3D6;margin:24px 0">{en}'
            '<p style="margin:24px 0 0;color:#7A6D61;font-size:13px">Si vous n’attendiez pas ce courriel, ignorez-le. · '
            'If you weren’t expecting this email, ignore it.<br>Belcentra · '
            '<a href="mailto:support@belcentra.com" style="color:#C94F1D">support@belcentra.com</a></p></div></div>')
    sent = send(acc.email, subject, text, html)
    record("welcome-sent", acc, "sent" if sent else "not sent (email off)")
    return sent
