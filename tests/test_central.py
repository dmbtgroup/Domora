import pytest
from itsdangerous import URLSafeTimedSerializer

from condo import central
from condo.extensions import db
from condo.models import User

from .conftest import login

KEY = "shared-secret"


@pytest.fixture
def central_app(app, monkeypatch):
    app.config.update(CENTRAL_LOGIN=True, CONDO_SLUG="condo5077", BELCENTRA_KEY=KEY, ACCOUNTS_URL="https://acc.example")
    calls = []

    def fake_call(path, payload):
        calls.append((path, payload))
        if path == "/api/password" and payload["email"] == "multi@test.com":
            return 409, {}
        return 200, {"ok": True, "members": len(payload.get("members", []))}
    monkeypatch.setattr(central, "_call", fake_call)
    app.central_calls = calls
    return app


@pytest.fixture
def admin_client(central_app, client):
    """With central sign-in on, the board member arrives from belcentra.com."""
    client.get(f"/auth/handoff?pass={make_pass(email='admin@test.com', nonce='n-admin', lang='en')}")
    return client


def make_pass(**over):
    data = {"email": "alice@test.com", "name": "Alice", "aud": "condo5077", "nonce": "n-1", "admin": False, "lang": "fr"}
    data.update(over)
    return URLSafeTimedSerializer(KEY, salt="belcentra-handoff").dumps(data)


def test_one_time_pass_signs_in_once(central_app, client):
    resp = client.get(f"/auth/handoff?pass={make_pass()}")
    assert resp.status_code == 302 and resp.headers["Location"] == "/"
    assert client.get("/units/").status_code in (200, 403)  # signed in (owners may not see every page)
    client.post("/logout")
    assert client.get(f"/auth/handoff?pass={make_pass()}").status_code == 403  # same pass again


def test_passes_for_another_condo_or_forged_are_refused(central_app, client):
    assert "acc.example/sign-in" in client.get(f"/auth/handoff?pass={make_pass(aud='other', nonce='n-2')}").headers["Location"]
    forged = URLSafeTimedSerializer("wrong-key", salt="belcentra-handoff").dumps({"email": "admin@test.com", "aud": "condo5077", "nonce": "n-3"})
    assert "acc.example/sign-in" in client.get(f"/auth/handoff?pass={forged}").headers["Location"]
    assert client.get("/units/").status_code == 302  # still signed out
    assert client.get(f"/auth/handoff?pass={make_pass(email='stranger@x.com', nonce='n-4')}").status_code == 403


def test_belcentra_admin_gets_an_admin_account_here(central_app, client):
    client.get(f"/auth/handoff?pass={make_pass(email='admin@belcentra.example', admin=True, nonce='n-5')}")
    user = db.session.scalar(db.select(User).where(User.email == "admin@belcentra.example"))
    assert user.role == "admin" and not user.check_password("")
    assert client.get("/units/").status_code == 200


def test_sign_in_and_out_go_through_belcentra(central_app, client):
    assert client.get("/login").headers["Location"] == "https://acc.example/sign-in"
    assert client.get("/login?local=1").headers["Location"] == "https://acc.example/sign-in"  # no way around it
    assert client.post("/login", data={"email": "alice@test.com", "password": "password"}).headers["Location"] == "https://acc.example/sign-in"
    assert client.get("/units/").status_code == 302  # still signed out
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-9')}")
    assert client.post("/logout").headers["Location"] == "https://acc.example/signed-out?from=condo5077"


def test_account_changes_are_sent_with_new_passwords_only(central_app, admin_client):
    calls = central_app.central_calls
    admin_client.post("/residents/new", data={"name": "Newcomer", "email": "new@test.com", "role": "owner",
                                              "unit_id": "1", "password": "password123"})
    path, payload = calls[-1]
    assert path == "/api/members/sync"
    by_email = {m["email"]: m for m in payload["members"]}
    assert by_email["new@test.com"]["password_hash"] and "password_hash" not in by_email["alice@test.com"]
    assert by_email["admin@test.com"]["board"] is True and by_email["alice@test.com"]["board"] is False


def test_board_sends_a_password_email_instead_of_setting_passwords(central_app, admin_client):
    alice = db.session.scalar(db.select(User).where(User.email == "alice@test.com"))
    before = alice.password_hash
    page = admin_client.get(f"/residents/{alice.id}/edit").data.decode()
    assert "Send a password email" in page and "Reset password" not in page and "Set a password" not in page
    # the old pages no longer change anyone's password
    admin_client.post(f"/residents/{alice.id}/reset-password")
    admin_client.post(f"/residents/{alice.id}/password", data={"password": "something new 1", "confirm": "something new 1"})
    assert db.session.get(User, alice.id).password_hash == before
    central_app.central_calls.clear()
    resp = admin_client.post(f"/residents/{alice.id}/password-email")
    assert central_app.central_calls == [("/api/reset-link", {"email": "alice@test.com"})]
    assert "Email sent to alice@test.com" in admin_client.get(resp.headers["Location"]).data.decode()


def test_off_by_default(app, client):
    assert client.get("/login").status_code == 200
    assert client.get(f"/auth/handoff?pass={make_pass()}").status_code == 404


def test_missing_passwords_are_sent_once_when_asked(app, monkeypatch):
    app.config.update(CONDO_SLUG="condo5077", BELCENTRA_KEY=KEY)
    sent = []

    def fake_call(path, payload):
        sent.append(payload)
        need = [] if any("password_hash" in m for m in payload["members"]) else ["alice@test.com"]
        return 200, {"members": len(payload["members"]), "need_passwords": need}
    monkeypatch.setattr(central, "_call", fake_call)
    assert central.push_members() == 3
    assert len(sent) == 2 and [m["email"] for m in sent[1]["members"] if "password_hash" in m] == ["alice@test.com"]


def test_arriving_from_belcentra_signs_out_there_too(central_app, client):
    central_app.config["CENTRAL_LOGIN"] = False  # connected, not yet the only way in
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-6')}")
    assert client.get("/").headers.get("Cache-Control") == "no-store"
    assert client.post("/logout").headers["Location"] == "https://acc.example/signed-out?from=condo5077"
    login(client, "alice@test.com")  # the condo's own sign-in page: stays here
    assert "acc.example" not in client.post("/logout").headers["Location"]


def test_belcentra_links_shown_to_people_who_came_from_there(central_app, client):
    central_app.config["CENTRAL_LOGIN"] = False
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-7')}")
    page = client.get("/account").data.decode()
    assert "acc.example/two-step/setup?back=condo5077" in page  # two-step not on yet
    client.post("/logout")
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-8', two_step=True)}")
    assert "acc.example/two-step/change?back=condo5077" in client.get("/account").data.decode()


def test_condo_menu_security_card_and_return_to_profile(central_app, client):
    condos = [["condo5077", "Condo 5077"], ["jardins", "Les Jardins du Parc"]]
    resp = client.get(f"/auth/handoff?pass={make_pass(nonce='n-10', lang='en', condos=condos, to='/account', two_step=True)}")
    assert resp.headers["Location"] == "/account"  # back to the profile after a change at belcentra.com
    page = client.get("/account").data.decode()
    assert 'class="condo-menu"' in page and "https://acc.example/go/jardins" in page
    assert "acc.example/account/password?back=condo5077" in page and "acc.example/two-step/codes?back=condo5077" in page
    assert "acc.example/terms" in page and "Switch condo" not in page
    client.post("/logout")
    assert client.get(f"/auth/handoff?pass={make_pass(nonce='n-11', to='//evil.example')}").headers["Location"] == "/"


def test_one_condo_no_menu(central_app, client):
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-12', condos=[['condo5077', 'Condo 5077']])}")
    assert 'class="condo-menu"' not in client.get("/").data.decode()


def test_signed_out_everywhere_from_belcentra(central_app, client):
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-13')}")
    assert client.get("/auth/end").headers["Location"] == "https://acc.example/signed-out/next"
    assert client.get("/units/").status_code == 302


def test_email_change_is_sent_as_a_rename(central_app, admin_client):
    from flask import g
    from condo.models import User
    user = db.session.scalar(db.select(User).where(User.email == "alice@test.com"))
    user.email = "alice.new@test.com"
    db.session.flush()
    assert ("alice@test.com", "alice.new@test.com") in g.central_renames
    central_app.central_calls.clear()
    central.push_members(renames=g.central_renames)
    assert central_app.central_calls[-1][1]["renames"] == [{"from": "alice@test.com", "to": "alice.new@test.com"}]


def test_condo_portal_is_kept_out_of_search_engines(client):
    assert client.get("/login").headers["X-Robots-Tag"] == "noindex, nofollow"


def test_sections_switched_off_by_belcentra_disappear(central_app, admin_client):
    import hashlib, hmac, json, time
    body = json.dumps({"off": ["amenities", "votes", "not-a-section"]}).encode()
    ts = str(int(time.time()))
    sig = hmac.new(KEY.encode(), f"to-condo.{ts}.".encode() + body, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Belcentra-Time": ts}
    assert admin_client.post("/auth/sections", data=body, headers=dict(headers, **{"X-Belcentra-Signature": "bad"})).status_code == 403
    assert admin_client.post("/auth/sections", data=body, headers=dict(headers, **{"X-Belcentra-Signature": sig})).status_code == 200
    assert central.sections_off() == {"amenities", "votes"}
    assert admin_client.get("/votes/").status_code == 404 and admin_client.get("/amenities/").status_code == 404
    page = admin_client.get("/").data.decode()
    assert 'href="/votes/"' not in page and 'href="/amenities/"' not in page and 'href="/documents/"' in page


def test_counts_go_with_the_member_list_and_sections_come_back(central_app):
    central_app.central_calls.clear()
    from condo import central as c
    orig = c._call
    c._call = lambda path, payload: (central_app.central_calls.append((path, payload)), (200, {"sections_off": ["amenities"]}))[1]
    try:
        c.push_members()
    finally:
        c._call = orig
    stats = central_app.central_calls[-1][1]["stats"]
    assert stats["units"] == 3 and stats["users"] == 3 and "owners" in stats and "tenants" in stats
    assert "alice@test.com" not in json_dumps(stats)
    assert c.sections_off() == {"amenities"}


def json_dumps(x):
    import json
    return json.dumps(x)


def test_belcentra_admin_always_has_a_way_back(central_app, client):
    client.get(f"/auth/handoff?pass={make_pass(email='admin@belcentra.example', admin=True, nonce='n-20', lang='en', condos=[['condo5077', 'Condo 5077']])}")
    page = client.get("/").data.decode()
    assert 'class="admin-bar"' in page and "https://acc.example/admin/" in page and "Back to admin" in page
    assert 'class="condo-menu"' in page  # the condo menu offers the admin page too
    assert "temporary administrator" not in page  # that set-up message is for a condo's own first admin
    client.post("/logout")
    client.get(f"/auth/handoff?pass={make_pass(nonce='n-21')}")
    assert 'class="admin-bar"' not in client.get("/").data.decode()  # nobody else sees it


def test_board_is_told_a_welcome_email_goes_out(central_app, client):
    from condo.models import Unit
    client.get(f"/auth/handoff?pass={make_pass(email='admin@test.com', nonce='n-30', lang='en')}")
    u = db.session.scalar(db.select(Unit).where(Unit.number == "201"))
    client.post("/residents/new", data={"name": "Carol", "email": "carol@test.com", "role": "owner",
                                       "password": "password123", "unit_id": str(u.id)})
    assert "receive an email from Belcentra" in client.get("/").data.decode()


def test_new_login_needs_no_password_with_belcentra_sign_in(central_app, admin_client):
    from condo.models import Unit
    page = admin_client.get("/residents/new").data.decode()
    assert 'name="password"' not in page and "link to choose their password" in page
    u = db.session.scalar(db.select(Unit).where(Unit.number == "201"))
    admin_client.post("/residents/new", data={"name": "Dana", "email": "dana@test.com", "role": "owner", "unit_id": str(u.id)})
    assert db.session.scalar(db.select(User).where(User.email == "dana@test.com")) is not None
