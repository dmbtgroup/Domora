import io
import hashlib
import hmac
import json
import re
import time

import pyotp
import pytest
from itsdangerous import URLSafeTimedSerializer

from accounts import create_app
from accounts.models import Account, Membership, TermsAcceptance, db
from accounts.views import TERMS_VERSION

CONDOS = {"condo5077": {"name": "Condo 5077", "url": "https://condo5077.example", "key": "k-5077"},
          "jardins": {"name": "Les Jardins du Parc", "url": "https://jardins.example", "key": "k-jardins"}}


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "test", "CONDOS": CONDOS,
                      "MAIL_ENABLED": True})
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()


def add(email, password="correct horse 1", memberships=(), admin=False, terms=True):
    acc = Account(email=email, name=email.split("@")[0].title(), is_platform_admin=admin)
    acc.set_password(password)
    for condo, role, board in memberships:
        acc.memberships.append(Membership(condo=condo, role=role, board=board))
    db.session.add(acc)
    db.session.commit()
    if terms:
        db.session.add(TermsAcceptance(account_id=acc.id, version=TERMS_VERSION))
        db.session.commit()
    return acc


def csrf(c):
    with c.session_transaction() as s:
        return s.setdefault("csrf", "tok")


def post(c, path, **data):
    return c.post(path, data=dict(data, csrf=csrf(c)))


def sign_in(c, email, password="correct horse 1"):
    c.get("/sign-in")
    return post(c, "/sign-in", email=email, password=password)


def read_pass(location, key):
    token = location.split("pass=", 1)[1]
    return URLSafeTimedSerializer(key, salt="belcentra-handoff").loads(token, max_age=60)


def test_public_pages(app):
    c = app.test_client()
    assert c.get("/").status_code == 200 and 'href="/sign-in"' in c.get("/").data.decode()
    assert c.get("/pricing").status_code == 200 and c.get("/site.css").status_code == 200


def test_one_condo_goes_straight_in_with_a_one_time_pass(app):
    add("owner@x.example", memberships=[("condo5077", "Owner", False)])
    c = app.test_client()
    assert sign_in(c, "owner@x.example").headers["Location"].endswith("/condos")
    resp = c.get("/condos")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/go/condo5077")
    resp = c.get("/go/condo5077")
    assert resp.headers["Location"].startswith("https://condo5077.example/auth/handoff?pass=")
    data = read_pass(resp.headers["Location"], "k-5077")
    assert data["email"] == "owner@x.example" and data["aud"] == "condo5077" and data["nonce"] and not data["admin"]
    with pytest.raises(Exception):  # another condo's key can't read it
        read_pass(resp.headers["Location"], "k-jardins")


def test_several_condos_get_a_picker_and_only_their_own(app):
    add("two@x.example", memberships=[("condo5077", "Owner", False), ("jardins", "Tenant", False)])
    c = app.test_client()
    sign_in(c, "two@x.example")
    page = c.get("/condos").data.decode()
    assert "Condo 5077 · Owner" in page and "Les Jardins du Parc · Tenant" in page
    add("one@x.example", memberships=[("condo5077", "Owner", False)])
    c2 = app.test_client()
    sign_in(c2, "one@x.example")
    assert c2.get("/go/jardins").status_code == 403  # not theirs


def test_platform_admin_opens_every_condo(app):
    add("admin@belcentra.com", admin=True)
    acc = db.session.scalar(db.select(Account))
    acc.totp_secret, acc.totp_enabled = pyotp.random_base32(), True
    db.session.commit()
    c = app.test_client()
    sign_in(c, "admin@belcentra.com")
    post(c, "/sign-in/code", code=pyotp.TOTP(acc.totp_secret).now())
    assert c.get("/condos").headers["Location"].endswith("/admin/")  # the admin lands on the condo list
    page = c.get("/admin/").data.decode()
    assert "Condo 5077" in page and "Les Jardins du Parc" in page and "/go/jardins" in page
    assert read_pass(c.get("/go/jardins").headers["Location"], "k-jardins")["admin"] is True


def test_wrong_password_and_lockout(app):
    add("p@x.example")
    c = app.test_client()
    for _ in range(5):
        assert sign_in(c, "p@x.example", "nope").status_code == 400
    assert sign_in(c, "p@x.example").status_code == 429  # locked even with the right password
    assert sign_in(c, "nobody@x.example", "nope").status_code == 400  # same answer for unknown emails


def test_board_members_must_set_up_two_step_then_use_it(app):
    add("pres@x.example", memberships=[("condo5077", "President", True)])
    c = app.test_client()
    assert sign_in(c, "pres@x.example").headers["Location"].endswith("/two-step/setup")
    assert c.get("/go/condo5077").headers["Location"].endswith("/two-step/setup")  # can't skip it
    c.get("/two-step/setup")
    with c.session_transaction() as s:
        secret = s["totp_setup"]
    page = post(c, "/two-step/setup", code=pyotp.TOTP(secret).now()).data.decode()
    codes = re.findall(r"<code>([0-9a-f]{4}-[0-9a-f]{4})</code>", page)
    assert len(codes) == 10
    post(c, "/sign-out")
    assert sign_in(c, "pres@x.example").headers["Location"].endswith("/sign-in/code")
    assert c.get("/condos").status_code == 302  # not signed in until the code
    assert post(c, "/sign-in/code", code="000000").status_code == 200
    assert post(c, "/sign-in/code", code=codes[0]).headers["Location"].endswith("/condos")  # a backup code
    post(c, "/sign-out")
    sign_in(c, "pres@x.example")
    assert post(c, "/sign-in/code", code=codes[0]).status_code == 200  # each backup code works once


def test_forms_need_the_csrf_token(app):
    add("p@x.example")
    c = app.test_client()
    c.get("/sign-in")
    assert c.post("/sign-in", data={"email": "p@x.example", "password": "correct horse 1"}).status_code == 400


def test_forced_password_change_and_reset_by_email(app):
    acc = add("p@x.example", memberships=[("condo5077", "Owner", False)])
    acc.must_change_password = True
    db.session.commit()
    c = app.test_client()
    sign_in(c, "p@x.example")
    assert c.get("/condos").headers["Location"].endswith("/account/password")
    post(c, "/account/password", current="correct horse 1", new="a brand new one", confirm="a brand new one")
    assert c.get("/condos").status_code == 302 and "/go/condo5077" in c.get("/condos").headers["Location"]
    post(c, "/sign-out")
    post(c, "/password/forgot", email="p@x.example")
    mail = app.extensions["sent_mail"][-1]
    link = re.search(r"(/password/reset/\S+)", mail["text"]).group(1)
    post(c, link, new="reset password 1", confirm="reset password 1")
    assert sign_in(c, "p@x.example", "reset password 1").headers["Location"].endswith("/condos")
    assert post(c, link, new="again again 1", confirm="again again 1").headers["Location"].endswith("/password/forgot")  # used


def _api(c, path, slug, key, body):
    raw, ts = json.dumps(body).encode(), str(int(time.time()))
    sig = hmac.new(key.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return c.post(path, data=raw, content_type="application/json",
                  headers={"X-Belcentra-Condo": slug, "X-Belcentra-Time": ts, "X-Belcentra-Signature": sig})


def test_condos_sync_members_with_signed_calls(app):
    c = app.test_client()
    from werkzeug.security import generate_password_hash
    h = generate_password_hash("from the condo 1")
    member = {"email": "New@x.example", "name": "New Owner", "role": "Owner", "board": False, "password_hash": h}
    assert _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [member]}).status_code == 200
    assert sign_in(c, "new@x.example", "from the condo 1").status_code == 302  # kept the condo's password
    assert _api(c, "/api/members/sync", "condo5077", "wrong-key", {"members": []}).status_code == 403
    assert _api(c, "/api/members/sync", "jardins", "k-5077", {"members": []}).status_code == 403
    _api(c, "/api/members/sync", "jardins", "k-jardins", {"members": [{"email": "new@x.example", "role": "Tenant"}]})
    # condo5077's board can't reset a password that also opens another condo
    resp = _api(c, "/api/password", "condo5077", "k-5077", {"email": "new@x.example", "password_hash": h, "must_change": True})
    assert resp.status_code == 409
    _api(c, "/api/members/sync", "jardins", "k-jardins", {"members": []})  # jardins no longer lists them
    m = db.session.scalar(db.select(Membership).where(Membership.condo == "jardins"))
    assert m.active is False
    assert _api(c, "/api/password", "condo5077", "k-5077", {"email": "new@x.example", "password_hash": h, "must_change": True}).status_code == 200


def test_signing_out_of_a_condo_ends_the_belcentra_session(app):
    add("o@x.example", memberships=[("condo5077", "Owner", False)])
    c = app.test_client()
    sign_in(c, "o@x.example")
    assert c.get("/signed-out").headers["Location"] == "/signed-out/next"
    assert c.get("/signed-out/next").headers["Location"] == "/"  # belcentra.com home page
    assert c.get("/condos").headers["Location"].startswith("/sign-in")


def test_sync_asks_for_missing_passwords_once(app):
    c = app.test_client()
    r = _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [{"email": "a@x.example", "role": "Owner"}]})
    assert r.get_json()["need_passwords"] == ["a@x.example"]
    from werkzeug.security import generate_password_hash
    m = {"email": "a@x.example", "role": "Owner", "password_hash": generate_password_hash("their own pw 1")}
    assert _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [m]}).get_json()["need_passwords"] == []


def test_platform_admin_from_settings(monkeypatch):
    monkeypatch.setenv("PLATFORM_ADMIN_EMAIL", "Admin@Belcentra.com")
    monkeypatch.setenv("PLATFORM_ADMIN_PASSWORD", "first password 1")
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t", "CONDOS": CONDOS})
    with app.app_context():
        acc = db.session.scalar(db.select(Account))
        assert acc.email == "admin@belcentra.com" and acc.is_platform_admin and acc.must_change_password


def test_email_off_sends_nothing(app):
    app.config["MAIL_ENABLED"] = False
    app.config["RESEND_API_KEY"] = "re_test"
    add("p@x.example")
    c = app.test_client()
    page = c.get("/password/forgot").get_data(as_text=True)
    assert "board member" in page and 'name="email"' not in page
    post(c, "/password/forgot", email="p@x.example")
    from accounts.mail import send
    with app.test_request_context():
        assert send("p@x.example", "s", "t") is False
    assert not app.extensions.get("sent_mail") or all(m["subject"] == "s" for m in app.extensions["sent_mail"])


def test_save_for_this_device_skips_the_code_next_time(app):
    acc = add("board@x.example", memberships=[("condo5077", "admin", True)])
    acc.totp_secret, acc.totp_enabled = pyotp.random_base32(), True
    db.session.commit()
    c = app.test_client()
    sign_in(c, "board@x.example")
    post(c, "/sign-in/code", code=pyotp.TOTP(acc.totp_secret).now(), save_device="on")
    assert c.get("/condos").headers.get("Cache-Control") == "no-store"
    post(c, "/sign-out")
    assert sign_in(c, "board@x.example").headers["Location"].endswith("/condos")  # no code asked
    other = app.test_client()  # another device still needs the code
    assert sign_in(other, "board@x.example").headers["Location"].endswith("/sign-in/code")
    acc.totp_secret = pyotp.random_base32()  # a new two-step key forgets saved devices
    db.session.commit()
    post(c, "/sign-out")
    assert sign_in(c, "board@x.example").headers["Location"].endswith("/sign-in/code")


def test_change_authenticator_needs_password_and_code(app):
    acc = add("board@x.example", memberships=[("condo5077", "admin", True)])
    old = pyotp.random_base32()
    acc.totp_secret, acc.totp_enabled = old, True
    db.session.commit()
    c = app.test_client()
    sign_in(c, "board@x.example")
    post(c, "/sign-in/code", code=pyotp.TOTP(old).now())
    assert c.get("/two-step/setup").headers["Location"].endswith("/two-step/change")  # no shortcut
    post(c, "/two-step/change", password="wrong password", code=pyotp.TOTP(old).now())
    assert c.get("/two-step/setup").status_code == 302
    assert post(c, "/two-step/change", password="correct horse 1", code=pyotp.TOTP(old).now()).headers["Location"].endswith("/two-step/setup")
    c.get("/two-step/setup")
    with c.session_transaction() as s:
        new = s["totp_setup"]
    assert db.session.get(Account, acc.id).totp_secret == old  # old key works until the new one is confirmed
    page = post(c, "/two-step/setup", code=pyotp.TOTP(new).now()).data.decode()
    assert db.session.get(Account, acc.id).totp_secret == new and page.count("<li") >= 10
    assert c.get("/two-step/setup").headers["Location"].endswith("/two-step/change")  # one change per confirmation


def test_terms_must_be_accepted_once_per_version(app):
    acc = add("owner@x.example", memberships=[("condo5077", "owner", False)], terms=False)
    c = app.test_client()
    assert sign_in(c, "owner@x.example").headers["Location"].endswith("/condos")
    assert c.get("/condos").headers["Location"].endswith("/terms/accept")
    assert c.get("/go/condo5077").headers["Location"].endswith("/terms/accept")  # no way around it
    post(c, "/terms/accept")  # box not ticked
    assert c.get("/condos").headers["Location"].endswith("/terms/accept")
    post(c, "/terms/accept", accept="on")
    assert "condo5077" in c.get("/condos").headers["Location"]
    assert db.session.scalar(db.select(TermsAcceptance).where(TermsAcceptance.account_id == acc.id)).version == TERMS_VERSION
    for path in ("/terms", "/privacy", "/fr/conditions", "/fr/confidentialite"):  # public, one language each
        assert "support@belcentra.com" in c.get(path).data.decode()


def test_sign_out_goes_to_the_home_page(app):
    add("o@x.example", memberships=[("condo5077", "Owner", False)])
    c = app.test_client()
    sign_in(c, "o@x.example")
    assert post(c, "/sign-out").headers["Location"] == "/signed-out/next"
    assert c.get("/signed-out/next").headers["Location"] == "/"
    assert c.get("/condos").headers["Location"].startswith("/sign-in")


def test_sign_out_passes_through_every_condo_opened(app):
    add("both@x.example", memberships=[("condo5077", "Owner", False), ("jardins", "Owner", False)])
    c = app.test_client()
    sign_in(c, "both@x.example")
    data = read_pass(c.get("/go/condo5077").headers["Location"], "k-5077")
    assert data["condos"] == [["condo5077", "Condo 5077"], ["jardins", "Les Jardins du Parc"]]
    c.get("/go/jardins")
    c.get("/signed-out?from=jardins")  # signed out in Les Jardins: Condo 5077 too, then home
    assert c.get("/signed-out/next").headers["Location"] == "https://condo5077.example/auth/end"
    assert c.get("/signed-out/next").headers["Location"] == "/"
    assert c.get("/condos").headers["Location"].startswith("/sign-in")


def test_security_pages_return_to_the_condo_profile(app):
    acc = add("board@x.example", memberships=[("condo5077", "admin", True)])
    acc.totp_secret, acc.totp_enabled = pyotp.random_base32(), True
    db.session.commit()
    c = app.test_client()
    sign_in(c, "board@x.example")
    post(c, "/sign-in/code", code=pyotp.TOTP(acc.totp_secret).now())
    c.get("/account/password?back=condo5077")
    resp = post(c, "/account/password", current="correct horse 1", new="a brand new pass", confirm="a brand new pass")
    assert resp.headers["Location"].startswith("/go/condo5077") and "to=/account" in resp.headers["Location"]
    assert read_pass(c.get(resp.headers["Location"]).headers["Location"], "k-5077")["to"] == "/account"
    c.get("/account/password?back=https://evil.example")  # only known condos
    with c.session_transaction() as s:
        assert "back" not in s
    c.get("/two-step/codes?back=condo5077")
    page = post(c, "/two-step/codes", password="a brand new pass", code=pyotp.TOTP(acc.totp_secret).now()).data.decode()
    assert page.count("<li><code>") == 10 and "/go/condo5077" in page


def test_email_change_keeps_the_account_when_only_this_condo_uses_it(app):
    solo = add("old@x.example", memberships=[("condo5077", "Owner", False)])
    multi = add("shared@x.example", memberships=[("condo5077", "Owner", False), ("jardins", "Owner", False)])
    c = app.test_client()
    _api(c, "/api/members/sync", "condo5077", "k-5077", {"renames": [{"from": "old@x.example", "to": "new@x.example"},
                                               {"from": "shared@x.example", "to": "taken@x.example"}],
                                    "members": [{"email": "new@x.example", "name": "Solo"},
                                                {"email": "taken@x.example", "name": "Multi"}]})
    assert db.session.get(Account, solo.id).email == "new@x.example" and db.session.get(Account, solo.id).password_hash
    assert db.session.get(Account, multi.id).email == "shared@x.example"  # used elsewhere: not moved


def test_public_pages_have_an_address_per_language_for_search_engines(app):
    c = app.test_client()
    for en, fr, word_en, word_fr in [("/", "/fr/", "all in one place", "tout au même endroit"),
                                     ("/pricing", "/fr/tarifs", "Three sizes", "Trois tailles"),
                                     ("/terms", "/fr/conditions", "Terms of use", "Conditions d’utilisation")]:
        page_en, page_fr = c.get(en).data.decode(), c.get(fr).data.decode()
        assert '<html lang="en"' in page_en and '<html lang="fr"' in page_fr
        assert word_en in page_en and word_fr not in page_en and word_fr in page_fr and word_en not in page_fr
        for page in (page_en, page_fr):
            assert f'hreflang="en-CA" href="https://belcentra.com{en}"' in page and f'hreflang="fr-CA" href="https://belcentra.com{fr}"' in page
        assert f'rel="canonical" href="https://belcentra.com{fr}"' in page_fr
    assert '"@type": "FAQPage"' in c.get("/fr/tarifs").data.decode() or '"FAQPage"' in c.get("/fr/tarifs").data.decode()
    robots = c.get("/robots.txt").data.decode()
    assert "Disallow: /sign-in" in robots and "Sitemap: https://belcentra.com/sitemap.xml" in robots
    sitemap = c.get("/sitemap.xml").data.decode()
    assert sitemap.count("<url>") == 8 and "https://belcentra.com/fr/tarifs" in sitemap
    assert 'name="robots" content="noindex"' in c.get("/sign-in").data.decode()


def test_only_admin_at_belcentra_com_is_ever_an_admin(monkeypatch):
    monkeypatch.setenv("PLATFORM_ADMIN_EMAIL", "boss@other.example")
    monkeypatch.setenv("PLATFORM_ADMIN_PASSWORD", "first password 1")
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://", "SECRET_KEY": "t", "CONDOS": CONDOS})
    with app.app_context():
        assert db.session.scalar(db.select(Account)) is None  # another email in the settings: nobody is created
        sneaky = add("sneaky@x.example", admin=True, memberships=[("condo5077", "Owner", False)])  # flag set in the database
        assert not sneaky.is_belcentra_admin and not sneaky.needs_two_step
        c = app.test_client()
        sign_in(c, "sneaky@x.example")
        assert c.get("/admin/").status_code == 404
        assert [x[0] for x in __import__("accounts.views", fromlist=["_choices"])._choices(sneaky)] == ["condo5077"]
        assert read_pass(c.get("/go/condo5077").headers["Location"], "k-5077")["admin"] is False


def admin_client(app):
    acc = add("admin@belcentra.com", admin=True)
    acc.totp_secret, acc.totp_enabled = pyotp.random_base32(), True
    db.session.commit()
    c = app.test_client()
    sign_in(c, "admin@belcentra.com")
    post(c, "/sign-in/code", code=pyotp.TOTP(acc.totp_secret).now())
    return c


def test_admin_sees_counts_switches_sections_and_history(app, monkeypatch):
    from accounts import admin as admin_mod
    sent = []
    monkeypatch.setattr(admin_mod, "post_to_condo", lambda slug, path, payload: sent.append((slug, path, payload)) or True)
    c = admin_client(app)
    r = _api(c, "/api/members/sync", "condo5077", "k-5077",
             {"members": [{"email": "o@x.example", "role": "Owner"}], "stats": {"units": 8, "owners": 10, "tenants": 3, "users": 13}})
    assert r.get_json()["sections_off"] == []
    page = c.get("/admin/").data.decode()
    assert "<b>13</b>" in page and "+8" in page  # Small: 5 included, 8 extra
    form = {k: "1" for k in admin_mod.SECTION_KEYS if k not in ("amenities", "reimbursements")}
    post(c, "/admin/condo/condo5077/sections", **form)
    assert sent[-1] == ("condo5077", "/auth/sections", {"off": ["amenities", "reimbursements"]})
    assert _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": []}).get_json()["sections_off"] == ["amenities", "reimbursements"]
    history = c.get("/admin/history?events=admin").data.decode()
    assert "Turned off a section: Amenities" in history and "admin@belcentra.com" in history
    page = c.get("/admin/condo/condo5077").data.decode()
    assert 'name="amenities" value="1">' in page and 'name="votes" value="1" checked>' in page


def test_admin_pages_are_hidden_from_everyone_else(app):
    add("board@x.example", memberships=[("condo5077", "admin", True)])
    c = app.test_client()
    assert c.get("/admin/").status_code == 404  # signed out
    sign_in(c, "board@x.example")
    assert c.get("/admin/").status_code == 404


def test_admin_forms_need_the_form_token(app):
    c = admin_client(app)
    assert c.post("/admin/condo/condo5077/sections", data={"votes": "1"}).status_code == 400


def test_new_people_get_a_welcome_email_to_choose_their_password(app):
    app.config["MAIL_ENABLED"] = True
    app.config["RESEND_API_KEY"] = "re_test"
    import accounts.mail as mail
    sent = []
    orig = mail.urllib.request.urlopen

    class Ok:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
    mail.urllib.request.urlopen = lambda req, timeout=10: sent.append(json.loads(req.data)) or Ok()
    try:
        c = app.test_client()
        # The condo's first list: people who already had a sign-in there are moved, no emails.
        _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [{"email": "old@x.example", "name": "Old"}]})
        assert sent == []
        # Someone new afterwards: one welcome email, French and English, with a link and no password.
        r = _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [
            {"email": "old@x.example", "name": "Old"}, {"email": "new@x.example", "name": "Léa Martin", "role": "Owner"}]})
        assert r.get_json()["need_passwords"] == ["old@x.example"]  # the new person chooses their own
        assert len(sent) == 1 and sent[0]["to"] == ["new@x.example"]
        msg = sent[0]
        assert "Condo 5077" in msg["subject"] and "Bonjour Léa Martin" in msg["text"] and "Hello Léa Martin" in msg["text"]
        assert "password" not in msg["text"].split("Your sign-in")[0].lower().replace("choose your password", "")
        link = re.search(r"https?://\S+/welcome/\S+", msg["text"]).group(0)
        path = link.split("belcentra.com", 1)[1]
        # Later lists don't send it again, and don't fill in a password for them either.
        _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [
            {"email": "old@x.example"}, {"email": "new@x.example", "password_hash": "pbkdf2:sha256:1$x$y"}]})
        assert len(sent) == 1
        acc = db.session.scalar(db.select(Account).where(Account.email == "new@x.example"))
        assert acc.password_hash is None
        # The link: choose a password once, then sign in.
        assert "Welcome to Belcentra" in c.get(path).data.decode()
        assert post(c, path, new="my own password", confirm="my own password").headers["Location"].endswith("/sign-in")
        assert c.get(path).headers["Location"].endswith("/sign-in")  # used: no longer works
        assert sign_in(c, "new@x.example", "my own password").headers["Location"].endswith("/condos")
    finally:
        mail.urllib.request.urlopen = orig


def test_no_welcome_email_while_email_is_off_so_the_board_password_still_works(app):
    c = app.test_client()
    _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [{"email": "old@x.example"}]})
    r = _api(c, "/api/members/sync", "condo5077", "k-5077", {"members": [{"email": "old@x.example"}, {"email": "b@x.example"}]})
    assert "b@x.example" in r.get_json()["need_passwords"]  # the board's temporary password is used, as today


import contextlib


@contextlib.contextmanager
def fake_resend(app, status=200):
    """Resend answers with `status`; yields the messages it received."""
    import urllib.error
    import accounts.mail as mail
    app.config["MAIL_ENABLED"], app.config["RESEND_API_KEY"] = True, "re_test"
    sent, orig = [], mail.urllib.request.urlopen

    class Ok:
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def fake(req, timeout=10):
        assert req.get_header("User-agent")  # Resend refuses requests without one
        sent.append(json.loads(req.data))
        if status >= 400:
            raise urllib.error.HTTPError(req.full_url, status, "Forbidden", {}, io.BytesIO(b'{"message":"refused"}'))
        r = Ok(); r.status = status
        return r
    mail.urllib.request.urlopen = fake
    try:
        yield sent
    finally:
        mail.urllib.request.urlopen = orig


def test_forgot_password_same_answer_for_everyone_and_at_most_one_email_every_5_minutes(app):
    add("p@x.example")
    c = app.test_client()
    c.get("/password/forgot")
    with fake_resend(app) as mails:
        answers = [post(c, "/password/forgot", email=e) for e in ("nobody@x.example", "p@x.example", "p@x.example")]
    assert all(r.headers["Location"].endswith("/sign-in") for r in answers)  # never says whether the email exists
    assert [m["to"] for m in mails] == [["p@x.example"]]  # nothing for the unknown address, one for the repeats
    m = mails[0]
    assert m["text"].startswith("Bonjour") and "Hello" in m["text"] and "/password/reset/" in m["html"]
    assert m["text"].index("Bonjour") < m["text"].index("Hello")


def test_a_refused_email_does_not_block_trying_again(app):
    add("p@x.example", memberships=[("condo5077", "Owner", False)])
    c = app.test_client()
    with fake_resend(app, 403) as mails:
        assert _api(c, "/api/reset-link", "condo5077", "k-5077", {"email": "p@x.example"}).status_code == 502
    with fake_resend(app) as mails:
        assert _api(c, "/api/reset-link", "condo5077", "k-5077", {"email": "p@x.example"}).get_json() == {"ok": True}
    assert len(mails) == 1


def test_a_condo_board_can_have_belcentra_email_a_password_link(app):
    add("p@x.example", memberships=[("condo5077", "Owner", False)])
    add("other@x.example", memberships=[("jardins", "Owner", False)])
    c = app.test_client()
    app.config["MAIL_ENABLED"] = False
    assert _api(c, "/api/reset-link", "condo5077", "k-5077", {"email": "p@x.example"}).status_code == 503  # email off
    app.config["MAIL_ENABLED"] = True
    assert _api(c, "/api/reset-link", "condo5077", "k-5077", {"email": "other@x.example"}).status_code == 404  # not theirs
    assert _api(c, "/api/reset-link", "condo5077", "wrong", {"email": "p@x.example"}).status_code == 403
    with fake_resend(app) as mails:
        assert _api(c, "/api/reset-link", "condo5077", "k-5077", {"email": "p@x.example"}).get_json() == {"ok": True}
        assert _api(c, "/api/reset-link", "condo5077", "k-5077", {"email": "p@x.example"}).get_json()["reason"] == "recent"
    assert [m["to"] for m in mails] == [["p@x.example"]]
