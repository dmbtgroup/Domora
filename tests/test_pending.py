"""Money brought in from a spreadsheet is Pending until a board member confirms it; then it's Posted."""
from datetime import date

from condo import pending, sheet_sync
from condo.extensions import db
from condo.models import Charge, Expense, Notification, Owner, Payment, PendingEntry, Unit, User

from .conftest import login
from .test_sheet_sync import make_sheet
from .test_staff import staff

YEAR = "/accounting/?view=year&year=2026"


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


def count(model):
    return db.session.scalar(db.select(db.func.count(model.id)))


def test_spreadsheet_money_is_pending_and_monthly_fees_are_posted(app):
    board_member()
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    # Monthly fees go straight in; payments, costs and opening balances wait.
    assert [c.kind for c in db.session.scalars(db.select(Charge))] == ["dues", "dues"]
    assert count(Payment) == 0 and count(Expense) == 0
    assert (len(waiting(kind="payment")), len(waiting(kind="expense")), len(waiting(kind="charge"))) == (3, 1, 2)
    assert {(e.fields or {}).get("kind") for e in waiting(kind="charge")} == {"opening"}
    assert unit("101").balance == 40000  # only October's fee so far
    # One bell notification per sync for each board member, not one per row. No email.
    notes = db.session.scalars(db.select(Notification).where(Notification.kind == "to_confirm")).all()
    assert [n.user.email for n in notes] == ["treasurer@test.com"]  # the board (the temporary admin once there is one)
    assert notes[0].url == "/accounting/#pending" and "waiting for confirmation" in notes[0].title
    sheet_sync.apply(sheet_sync.parse(make_sheet()))  # nothing new: nothing queued, no one told
    assert count(Notification) == 1 and len(waiting()) == 6


def test_panels_show_pending_above_posted_whatever_the_period(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    for url in (YEAR, "/accounting/?view=month&year=2025&month=1"):  # pending ignores the period
        page = admin_client.get(url).data.decode()
        payments = page[page.index('class="card panel-in"'):page.index('class="card panel-out"', page.index('class="card panel-in"'))]
        assert payments.index("Pending") < payments.index("Total pending") < payments.index("Posted")
        assert "$400.00" in payments and "$50.00" in payments and "Confirm all" in payments
        assert "Parking heaters" in page and "$1,954.58" in page  # the pending cost, shown as money spent
        assert "Opening balance" in page and 'id="pending-charges"' in page
        assert "entries from the spreadsheet are pending" in page
    # The old Pending page is gone; its links (in notifications already sent) open Accounting.
    resp = admin_client.get("/accounting/to-confirm")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/accounting/#pending")


def test_a_board_member_confirms_one_and_it_moves_to_posted(app, client):
    board_member()
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    login(client, "treasurer@test.com")
    cost = waiting(kind="expense")[0]
    resp = client.post(f"/accounting/pending/{cost.id}/confirm?back=/accounting/%3Fview%3Dyear%26year%3D2026")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/accounting/?view=year&year=2026")
    x = db.session.scalar(db.select(Expense))
    assert x.amount_cents == -195458 and x.origin == "sheet"
    assert x.confirmed_by == "Tina Treasurer (treasurer@test.com)" and x.confirmed_at is not None
    entry = db.session.get(PendingEntry, cost.id)
    assert (entry.status, entry.decided_by_email, entry.record_id) == ("confirmed", "treasurer@test.com", x.id)
    assert "Tina Treasurer (treasurer@test.com)" in client.get(f"/accounting/costs/{x.id}").data.decode()
    page = client.get(YEAR).data.decode()
    assert f"/pending/{cost.id}/confirm" not in page and "Parking heaters" in page  # now in Posted
    # Confirming twice does nothing more.
    client.post(f"/accounting/pending/{cost.id}/confirm")
    assert count(Expense) == 1


def test_confirm_all_posts_one_panel_at_a_time(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    resp = admin_client.post("/accounting/pending/confirm-all", data={"kind": "payment"}, follow_redirects=True)
    assert "3 entries confirmed and posted" in resp.data.decode()
    assert count(Payment) == 3 and len(waiting(kind="expense")) == 1 and len(waiting(kind="charge")) == 2
    assert {p.confirmed_by for p in db.session.scalars(db.select(Payment))} == {"Admin (admin@test.com)"}
    # In a unit's view, Confirm all covers that unit only.
    admin_client.post("/accounting/pending/confirm-all", data={"kind": "charge", "unit_id": str(unit("101").id)})
    assert [e.unit.number for e in waiting(kind="charge")] == ["102"]
    assert unit("101").balance == 10000 + 40000 - 40000 - 5000
    assert admin_client.post("/accounting/pending/confirm-all", data={"kind": "nonsense"}).status_code == 400


def test_rejected_rows_stay_out_even_after_the_next_sync(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    cost = waiting(kind="expense")[0]
    admin_client.post(f"/accounting/pending/{cost.id}/reject")
    assert db.session.get(PendingEntry, cost.id).decided_by == "Admin (admin@test.com)"
    summary = sheet_sync.apply(sheet_sync.parse(make_sheet()))
    assert summary["added"] == 0 and not waiting(kind="expense") and count(Expense) == 0


def test_owner_sees_their_pending_payments_without_buttons(app, client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    login(client, "alice@test.com")
    page = client.get(YEAR).data.decode()  # an owner's Accounting is their unit's view
    assert "Pending" in page and "Received, waiting for board confirmation" in page and "$400.00" in page
    assert "/pending/" not in page and "Confirm all" not in page
    assert "Leaf blower" not in page  # another unit's
    assert "Opening balance" not in page  # pending charges are for the board
    assert "Received, waiting for board confirmation" in client.get(f"/accounting/unit/{unit('101').id}").data.decode()
    entry = waiting(kind="payment", unit_id=unit("101").id)[0]
    assert client.post(f"/accounting/pending/{entry.id}/confirm").status_code == 403
    assert client.post("/accounting/pending/confirm-all", data={"kind": "payment"}).status_code == 403
    assert db.session.get(PendingEntry, entry.id).status == "pending"


def test_accounting_staff_see_pending_but_cannot_decide(app, client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    staff(["accounting_edit"])
    login(client, "staff@x.com")
    page = client.get(YEAR).data.decode()
    assert "Parking heaters" in page and "Total pending" in page and "/pending/" not in page
    entry = waiting()[0]
    for url in (f"/accounting/pending/{entry.id}/confirm", f"/accounting/pending/{entry.id}/reject"):
        assert client.post(url).status_code == 403
    assert client.get(f"/accounting/pending/{entry.id}").status_code == 403


def test_edit_before_confirming(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    cost = waiting(kind="expense")[0]
    form = admin_client.get(f"/accounting/pending/{cost.id}").data.decode()
    assert 'value="1954.58"' in form  # a cost shows as money spent, like the Costs panel
    resp = admin_client.post(f"/accounting/pending/{cost.id}", data={
        "entry_date": "2026-11-07", "amount": "1,900.00", "description": "Parking heaters (fixed)",
        "category": "repairs", "then": "confirm"})
    assert resp.status_code == 302
    x = db.session.scalar(db.select(Expense))
    assert (x.spent_on, x.amount_cents, x.description, x.category) == (date(2026, 11, 7), -190000,
                                                                        "Parking heaters (fixed)", "repairs")
    assert x.confirmed_by == "Admin (admin@test.com)"
    # Save without confirming: it stays pending.
    pay = waiting(kind="payment")[0]
    admin_client.post(f"/accounting/pending/{pay.id}", data={
        "entry_date": "2026-11-08", "amount": "12.34", "description": "", "unit_id": str(unit("102").id), "then": "save"})
    pay = db.session.get(PendingEntry, pay.id)
    assert (pay.status, pay.amount_cents, pay.unit_id) == ("pending", 1234, unit("102").id)


def test_a_clashing_opening_balance_is_refused(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    opening = waiting(kind="charge", unit_id=unit("101").id)[0]
    db.session.add(Charge(unit=unit("101"), kind="opening", period="2026-09", due_date=date(2026, 9, 30),
                          amount_cents=999, description="Entered by hand"))
    db.session.commit()
    page = admin_client.post(f"/accounting/pending/{opening.id}/confirm", follow_redirects=True).data.decode()
    assert "already has a opening charge for 2026-09" in page
    assert db.session.get(PendingEntry, opening.id).status == "pending"


def test_monthly_fees_left_waiting_by_the_previous_version_are_posted(app):
    pending.queue("charge", "dues", unit_id=unit("101").id, kind="dues", period="2026-03", description="March",
                  amount_cents=40000, due_date=date(2026, 3, 1))
    pending.queue("charge", "dues", unit_id=unit("102").id, kind="dues", period="2026-03", description="March",
                  amount_cents=35000, due_date=date(2026, 3, 1))
    db.session.add(Charge(unit=unit("102"), kind="dues", period="2026-03", due_date=date(2026, 3, 1),
                          amount_cents=35000, description="Already billed"))
    db.session.commit()
    assert pending.post_waiting_fees() == 2
    assert unit("101").balance == 40000 and unit("102").balance == 35000  # no double billing
    assert not waiting()
    assert pending.post_waiting_fees() == 0  # safe at every start-up


def test_generated_monthly_fees_are_posted_at_once(admin_client):
    admin_client.post("/accounting/generate", data={"period": "2026-03"})
    assert unit("101").balance == 40000 and not waiting()


def test_deleting_a_unit_removes_its_pending_entries(admin_client):
    sheet_sync.apply(sheet_sync.parse(make_sheet()))
    gone = unit("102").id
    assert waiting(unit_id=gone)
    db.session.delete(unit("102"))
    db.session.commit()
    assert not waiting(unit_id=gone) and waiting(unit_id=unit("101").id)
