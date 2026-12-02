from condo.extensions import db
from condo.models import Announcement, Notification, Unit, User

from .conftest import login


def _user(email):
    return db.session.scalar(db.select(User).where(User.email == email))


def _notified(email):
    return [n.title for n in db.session.scalars(db.select(Notification).where(Notification.user_id == _user(email).id))]


def test_everyone_is_the_default(admin_client):
    page = admin_client.get("/announcements/new").get_data(as_text=True)
    assert 'value="everyone" checked' in page
    admin_client.post("/announcements/new", data={"title": "Hello all", "body": "x", "send_to": "everyone"})
    assert _notified("alice@test.com") == ["New notice: Hello all"] and _notified("bob@test.com") == ["New notice: Hello all"]


def test_a_notice_for_owners_reaches_and_shows_only_to_owners(admin_client):
    admin_client.post("/announcements/new", data={"title": "Owners only", "body": "x", "send_to": "choose",
                                                  "groups": "owners"})
    assert _notified("alice@test.com") == ["New notice: Owners only"] and _notified("bob@test.com") == []
    assert "To: Owners" in admin_client.get("/announcements/").get_data(as_text=True)  # the board sees who got it
    # (Test clients share the app context here, so check what each person may see directly.)
    from condo.views.announcements import visible_notices
    assert [a.title for a in visible_notices(_user("alice@test.com"))] == ["Owners only"]
    assert visible_notices(_user("bob@test.com")) == []
    assert [a.title for a in visible_notices(_user("admin@test.com"))] == ["Owners only"]

def test_units_and_people_add_up(admin_client):
    u102 = db.session.scalar(db.select(Unit).where(Unit.number == "102"))
    admin_client.post("/announcements/new", data={"title": "Water", "body": "x", "send_to": "choose",
                                                  "units": str(u102.id)})
    assert _notified("bob@test.com") == ["New notice: Water"] and _notified("alice@test.com") == []
    item = db.session.scalar(db.select(Announcement))
    # Widening it later tells only the people just added.
    admin_client.post(f"/announcements/{item.id}/edit", data={"title": "Water", "body": "x", "send_to": "choose",
                                                              "units": str(u102.id), "people": str(_user("alice@test.com").id)})
    assert _notified("alice@test.com") == ["New notice: Water"] and _notified("bob@test.com") == ["New notice: Water"]
    assert "Unit 102 · Alice" in admin_client.get("/announcements/").get_data(as_text=True)


def test_choosing_nobody_is_refused(admin_client):
    r = admin_client.post("/announcements/new", data={"title": "Nobody", "body": "x", "send_to": "choose"})
    assert r.status_code == 400 and "Choose who receives this notice." in r.get_data(as_text=True)
    assert db.session.scalar(db.select(Announcement)) is None
