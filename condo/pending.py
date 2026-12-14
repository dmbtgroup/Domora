"""Money brought in from a spreadsheet waits for a board member to confirm it.

The Google Sheet sync (payments, costs, opening balances) and the Excel import (opening
balances) don't write straight into the books. They queue a PendingEntry instead, shown in the
"Pending" part of Accounting's panels. Until a board member confirms it, the entry counts in no
balance, report or reminder. Confirming creates the real Payment, Expense or Charge ("Posted")
and stamps it with the name and email of the person who confirmed it; rejecting keeps the entry
(and who rejected it) so the sheet never brings it back.

Monthly fees need no confirmation, whether from the sheet or the app's Generate button. Entries
a person types into the app, and money that follows a board member's own decision (an approved
reimbursement, a finished maintenance task), also go straight into the books.
"""
from flask import has_request_context, url_for
from sqlalchemy import func

from .extensions import db
from .i18n import lazy_gettext as _l, lazy_ngettext
from .models import Charge, Expense, Payment, PendingEntry, utcnow

MODELS = {"payment": Payment, "expense": Expense, "charge": Charge}
DATE_FIELD = {"payment": "paid_on", "expense": "spent_on", "charge": "due_date"}
TEXT_FIELD = {"payment": "notes", "expense": "description", "charge": "description"}
KIND_LABELS = {"payment": _l("Payment"), "expense": _l("Cost"), "charge": _l("Charge")}
SOURCE_LABELS = {"sheet": _l("Google Sheet"), "excel": _l("Excel import"), "dues": _l("Monthly dues")}
KINDS = tuple(MODELS)


class Clash(ValueError):
    """Confirming would create a second charge of the same kind for the same unit and month."""


def queue(entry_kind, source, /, *, unit=None, unit_id=None, sheet_key=None, source_data=None, **fields):
    """Add an entry to the confirmation queue instead of the books. `entry_kind` is 'payment',
    'expense' or 'charge'; `fields` are the keyword arguments the Payment, Expense or Charge
    would have been created with (a charge's own `kind` among them). The caller commits."""
    when = fields.pop(DATE_FIELD[entry_kind])
    text = fields.pop(TEXT_FIELD[entry_kind], None)
    entry = PendingEntry(kind=entry_kind, source=source, unit_id=unit.id if unit is not None else unit_id,
                         entry_date=when, amount_cents=fields.pop("amount_cents"), description=text,
                         sheet_key=sheet_key, source_data=source_data, fields=fields or None)
    db.session.add(entry)
    return entry


def waiting():
    """Entries still waiting, oldest first."""
    return db.select(PendingEntry).where(PendingEntry.status == "pending")


def listed(kind, unit_id=None):
    """Waiting entries of one kind ('payment', 'expense' or 'charge'), newest first; one unit's only
    when unit_id is given."""
    stmt = waiting().where(PendingEntry.kind == kind)
    if unit_id is not None:
        stmt = stmt.where(PendingEntry.unit_id == unit_id)
    return db.session.scalars(stmt.order_by(PendingEntry.entry_date.desc(), PendingEntry.id.desc())).all()


def payments_for(unit_id):
    """A unit's payments that arrived but aren't confirmed yet (shown to its owners as received)."""
    return listed("payment", unit_id)


def unit_net(unit_id):
    """What the unit's waiting entries would add to its balance once confirmed (charges − payments)."""
    rows = db.session.execute(db.select(PendingEntry.kind, func.sum(PendingEntry.amount_cents))
                              .where(PendingEntry.status == "pending", PendingEntry.unit_id == unit_id)
                              .group_by(PendingEntry.kind)).all()
    sums = dict(rows)
    return (sums.get("charge") or 0) - (sums.get("payment") or 0)


def waiting_charges():
    """(unit_id, kind, period) of the charges waiting, so the same month isn't queued twice."""
    taken = set()
    for e in db.session.scalars(waiting().where(PendingEntry.kind == "charge")):
        f = e.fields or {}
        if f.get("period"):
            taken.add((e.unit_id, f.get("kind"), f["period"]))
    return taken


def known_sheet_keys():
    """Sheet rows already queued, whatever became of them: the sync must not queue them again."""
    return set(db.session.scalars(db.select(PendingEntry.sheet_key).where(PendingEntry.sheet_key.is_not(None))))


def confirmed_by_key():
    """Confirmed sheet rows by their key."""
    return {e.sheet_key: e for e in db.session.scalars(db.select(PendingEntry).where(
        PendingEntry.status == "confirmed", PendingEntry.sheet_key.is_not(None)))}


def _decide(entry, user, status):
    entry.status = status
    entry.decided_by_id = user.id
    entry.decided_by_name = user.name
    entry.decided_by_email = user.email
    entry.decided_at = utcnow()


def confirm(entry, user):
    """Put the entry in the books, stamped with who confirmed it. Returns the new record.
    Raises Clash when the unit already has that month's charge. The caller commits."""
    if entry.status != "pending":
        raise ValueError("This entry was already decided.")
    record = _post(entry, f"{user.name} ({user.email})")
    _decide(entry, user, "confirmed")
    entry.record_id = record.id
    return record


def _post(entry, confirmed_by):
    f = dict(entry.fields or {})
    if entry.kind == "charge" and f.get("period"):
        exists = db.session.scalar(db.select(Charge.id).where(
            Charge.unit_id == entry.unit_id, Charge.kind == f.get("kind"), Charge.period == f["period"]))
        if exists:
            raise Clash(entry)
    f[DATE_FIELD[entry.kind]] = entry.entry_date
    f["amount_cents"] = entry.amount_cents
    text = entry.description or ""
    if entry.kind == "payment":
        f["notes"] = text or None
    else:
        f["description"] = text or str(SOURCE_LABELS.get(entry.source, entry.source))
    if entry.kind != "expense":
        f["unit_id"] = entry.unit_id
    if entry.sheet_key:
        f["sheet_key"] = entry.sheet_key
    if entry.source_data and entry.kind in ("payment", "expense"):
        f["source_data"] = entry.source_data
    record = MODELS[entry.kind](**f, confirmed_by=confirmed_by, confirmed_at=utcnow() if confirmed_by else None)
    db.session.add(record)
    db.session.flush()
    return record


def confirm_all(kind, user, unit_id=None):
    """Confirm every waiting entry of a kind (one unit's only when unit_id is given).
    Returns (confirmed, clashing entries). The caller commits."""
    done, clashes = 0, []
    for entry in reversed(listed(kind, unit_id)):  # oldest first
        try:
            confirm(entry, user)
            done += 1
        except Clash:
            clashes.append(entry)
    return done, clashes


def post_waiting_fees():
    """Monthly fees no longer need confirmation: post any an earlier version left waiting.
    Safe to run at every start-up."""
    posted = 0
    for entry in db.session.scalars(waiting().where(PendingEntry.kind == "charge")).all():
        if (entry.fields or {}).get("kind") != "dues":
            continue
        try:
            record = _post(entry, None)
            entry.status, entry.record_id = "confirmed", record.id
        except Clash:  # that month was billed some other way meanwhile
            entry.status = "rejected"
        entry.decided_by_name, entry.decided_at = "Automatic (monthly fees need no confirmation)", utcnow()
        posted += 1
    if posted:
        db.session.commit()
    return posted


def reject(entry, user):
    """Leave the entry out of the books for good. The caller commits."""
    if entry.status != "pending":
        raise ValueError("This entry was already decided.")
    _decide(entry, user, "rejected")


def announce(added, source):
    """Tell the board, under the bell, that new entries are waiting. No email. The caller commits."""
    if not added:
        return
    from . import notify
    url = url_for("billing.index", _anchor="pending") if has_request_context() else "/accounting/#pending"
    label = SOURCE_LABELS.get(source, source)
    title = lazy_ngettext("%(num)s new entry is waiting for confirmation (%(source)s)",
                          "%(num)s new entries are waiting for confirmation (%(source)s)", added, source=label)
    notify.send(notify.board(), title, url=url, kind="to_confirm")
