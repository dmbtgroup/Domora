"""Money the app adds on its own waits for a board member to confirm it."""
from datetime import date, datetime

from condo import sheet_sync
from condo.extensions import db
from condo.models import Charge, Expense, Notification, Owner, Payment, PendingEntry, Unit, User

from .conftest import login
from .test_sheet_sync import make_sheet
from .test_staff import staff


def unit(number):
    return db.session.scalar(db.select(Unit).where(Unit.number == number))


def waiting(**where):
    stmt = db.select(PendingEntry).where(PendingEntry.status == "pending")
    for k, v in where.items():
        stmt = stmt.where(getattr(PendingEntry, k) == v)
    return db.session.scalars(stmt.order_by(PendingEntry.id)).all()


def board_member(email="treasurer@test.com", name="Tina Treasurer"):
    """A plain owner account made a board member through the Directory (the usual way)."""
    home = unit("102")
    u = User(email=email, name=name, role="owner", unit=home)
    u.set_password("password123")
    db.session.add_all([u, Owner(unit=home, name=name, email=email, board_roles="treasurer")])
    db.session.commit()
    return u


def test_sheet_rows_wait_and_count_nowhere_until_confirmed(app):
    board_member()
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    assert db.session.scalar(db.select(db.func.count(Payment.id))) == 0
    assert db.session.scalar(db.select(db.func.count(Expense.id))) == 0
    assert db.session.scalar(db.select(db.func.count(Charge.id))) == 0
    assert unit("101").balance == 0 and len(waiting(source="sheet")) > 0
    # One notification per sync for each board member, not one per row. No email is sent.
    notes = db.session.scalars(db.select(Notification).where(Notification.kind == "to_confirm")).all()
    assert [n.user.email for n in notes] == ["treasurer@test.com"]  # the board (the temporary admin once there is one)
    assert all(n.url == "/accounting/to-confirm" and "waiting for confirmation" in n.title for n in notes)
    # A sync with nothing new queues nothing and tells no one.
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    assert db.session.scalar(db.select(db.func.count(Notification.id))) == len(notes)


def test_any_board_member_confirms_and_their_name_and_email_are_kept(app, client):
    board_member()
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    login(client, "treasurer@test.com")
    page = client.get("/accounting/to-confirm").data.decode()
    assert "Parking heaters" in page and "Confirm selected" in page
    ids = [str(e.id) for e in waiting()]
    resp = client.post("/accounting/to-confirm/confirm", data={"entry": ids}, follow_redirects=True)
    assert "confirmed and added to the books" in resp.data.decode()
    assert not waiting()
    assert unit("101").balance == 5000
    cost = db.session.scalar(db.select(Expense))
    assert cost.confirmed_by == "Tina Treasurer (treasurer@test.com)" and cost.confirmed_at is not None
    entry = db.session.scalar(db.select(PendingEntry).where(PendingEntry.kind == "expense"))
    assert (entry.status, entry.decided_by_name, entry.decided_by_email, entry.record_id) == \
        ("confirmed", "Tina Treasurer", "treasurer@test.com", cost.id)
    # Shown on the entry's own page and in the list of decisions.
    assert "Tina Treasurer (treasurer@test.com)" in client.get(f"/accounting/costs/{cost.id}").data.decode()
    page = client.get("/accounting/to-confirm").data.decode()
    assert "Nothing is waiting" in page and "by Tina Treasurer (treasurer@test.com)" in page


def test_rejected_rows_stay_out_even_after_the_next_sync(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    cost = waiting(kind="expense")[0]
    admin_client.post("/accounting/to-confirm/reject", data={"entry": [str(cost.id)]})
    assert db.session.get(PendingEntry, cost.id).status == "rejected"
    assert db.session.get(PendingEntry, cost.id).decided_by == "Admin (admin@test.com)"
    summary = sheet_sync.apply(sheet_sync.parse(make_sheet()))
    assert summary["added"] == 0 and not waiting(kind="expense")
    admin_client.post("/accounting/to-confirm/confirm", data={"entry": [str(e.id) for e in waiting()]})
    assert db.session.scalar(db.select(db.func.count(Expense.id))) == 0
    assert "Rejected" in admin_client.get("/accounting/to-confirm").data.decode()


def test_owner_sees_their_payment_as_received_but_waiting(app, client):
    row = [datetime(2026, 11, 20), "#101", "Alice Chen", "Fee payment", 125.0, "n/a", "Interac", None]
    sheet_sync.apply(sheet_sync.parse(make_sheet([row])))
    login(client, "alice@test.com")
    page = client.get(f"/accounting/unit/{unit('101').id}").data.decode()
    assert "Received, waiting for board confirmation" in page and "$125.00" in page
    # Only their own unit's payments, and they cannot see or decide on the queue.
    assert "Parking heaters" not in page
    assert client.get("/accounting/to-confirm").status_code == 403
    entry = waiting(kind="payment", unit_id=unit("101").id)[0]
    assert client.post("/accounting/to-confirm/confirm", data={"entry": [str(entry.id)]}).status_code == 403
    assert db.session.get(PendingEntry, entry.id).status == "pending"


def test_accounting_staff_can_look_but_not_decide(app, client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    staff(["accounting_edit"])
    login(client, "staff@x.com")
    page = client.get("/accounting/to-confirm").data.decode()
    assert "Parking heaters" in page and "Only board members can confirm" in page
    ids = [str(e.id) for e in waiting()]
    assert client.post("/accounting/to-confirm/confirm", data={"entry": ids}).status_code == 403
    assert client.post("/accounting/to-confirm/reject", data={"entry": ids}).status_code == 403
    assert client.get(f"/accounting/to-confirm/{ids[0]}").status_code == 403


def test_edit_before_confirming(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    cost = waiting(kind="expense")[0]
    resp = admin_client.post(f"/accounting/to-confirm/{cost.id}", data={
        "entry_date": "2026-11-07", "amount": "-1,900.00", "description": "Parking heaters (fixed)",
        "category": "repairs", "then": "confirm"})
    assert resp.status_code == 302
    x = db.session.scalar(db.select(Expense))
    assert (x.spent_on, x.amount_cents, x.description, x.category) == (date(2026, 11, 7), -190000,
                                                                        "Parking heaters (fixed)", "repairs")
    assert x.origin == "sheet" and x.confirmed_by == "Admin (admin@test.com)"
    # Save without confirming: it keeps waiting.
    pay = waiting(kind="payment")[0]
    admin_client.post(f"/accounting/to-confirm/{pay.id}", data={
        "entry_date": "2026-11-08", "amount": "12.34", "description": "", "unit_id": str(unit("102").id), "then": "save"})
    pay = db.session.get(PendingEntry, pay.id)
    assert (pay.status, pay.amount_cents, pay.unit_id) == ("pending", 1234, unit("102").id)


def test_generated_dues_wait_and_a_clash_is_refused(admin_client):
    admin_client.post("/accounting/generate", data={"period": "2026-03"})
    assert unit("101").balance == 0 and len(waiting(source="dues")) == 2
    # Someone enters March's dues for unit 101 by hand in the meantime.
    db.session.add(Charge(unit=unit("101"), kind="dues", period="2026-03", due_date=date(2026, 3, 1),
                          amount_cents=40000, description="March, by hand"))
    db.session.commit()
    resp = admin_client.post("/accounting/to-confirm/confirm", data={"entry": [str(e.id) for e in waiting()]},
                             follow_redirects=True)
    page = resp.data.decode()
    assert "1 entry confirmed" in page and "already has a dues charge for 2026-03" in page
    assert unit("101").balance == 40000 and unit("102").balance == 35000
    assert len(waiting()) == 1  # the clashing one, left for the board to reject


def test_accounting_page_points_the_board_to_what_is_waiting(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    page = admin_client.get("/accounting/").data.decode()
    assert "waiting for a board member to confirm" in page and "/accounting/to-confirm" in page


def test_deleting_a_unit_removes_its_waiting_entries(admin_client):
    admin_client.post("/accounting/generate", data={"period": "2026-03"})
    u = unit("102")
    db.session.delete(u)
    db.session.commit()
    assert len(waiting(source="dues")) == 1
