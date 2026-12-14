"""Accounting's "Pending" sections: confirm, edit or reject entries brought in from a spreadsheet.

Pending entries show at the top of Accounting's Payments, Costs and Charges panels (and in each
unit's view). Any board member can confirm one, confirm all, edit one before confirming it, or
reject one; each decision is stamped with their name and email. Accounting staff can see the
entries but not decide.
"""
from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import pending
from ..extensions import db
from ..i18n import gettext as _, ngettext
from ..models import COST_CATEGORIES, PendingEntry, Unit
from ..navigation import safe_back
from ..utils import parse_date, parse_money
from .billing import bp


def _board_only():
    if not current_user.is_admin:
        abort(403)


def _back():
    return redirect(safe_back() or url_for("billing.index", _anchor="pending"))


def _waiting_entry(entry_id):
    entry = db.session.get(PendingEntry, entry_id) or abort(404)
    if entry.status != "pending":
        flash(_("This entry was already decided."), "info")
        return None
    return entry


def _clash_message(entry):
    f = entry.fields or {}
    return _("Unit %(unit)s already has a %(kind)s charge for %(period)s, so this one was not added. "
             "Reject it, or remove the other charge first.", unit=entry.unit.number if entry.unit else "—",
             kind=f.get("kind", ""), period=f.get("period", ""))


@bp.route("/to-confirm")
@login_required
def to_confirm():
    """The old Pending page: its links (in notifications already sent) now open Accounting."""
    return redirect(url_for("billing.index", _anchor="pending"))


@bp.route("/pending/<int:entry_id>/confirm", methods=["POST"])
@login_required
def confirm_entry(entry_id):
    _board_only()
    entry = _waiting_entry(entry_id)
    if entry is not None:
        try:
            pending.confirm(entry, current_user)  # a clash is found before anything is written
            db.session.commit()
            flash(_("Confirmed and posted."), "success")
        except pending.Clash:
            flash(_clash_message(entry), "error")
    return _back()


@bp.route("/pending/<int:entry_id>/reject", methods=["POST"])
@login_required
def reject_entry(entry_id):
    _board_only()
    entry = _waiting_entry(entry_id)
    if entry is not None:
        pending.reject(entry, current_user)
        db.session.commit()
        flash(_("Rejected; it will not be added to the books."), "success")
    return _back()


@bp.route("/pending/confirm-all", methods=["POST"])
@login_required
def confirm_all():
    _board_only()
    kind = request.form.get("kind")
    if kind not in pending.KINDS:
        abort(400)
    raw = request.form.get("unit_id", "")
    done, clashes = pending.confirm_all(kind, current_user, int(raw) if raw.isdigit() else None)
    db.session.commit()
    if done:
        flash(ngettext("%(num)s entry confirmed and posted.", "%(num)s entries confirmed and posted.", done), "success")
    for entry in clashes:
        flash(_clash_message(entry), "error")
    return _back()


def _signed_amount(raw):
    """Amounts here may be negative (a credit, a refund)."""
    text = (raw or "").strip()
    negative = text.startswith("-") or text.startswith("−")
    cents = parse_money(text.lstrip("-−").strip())
    return -cents if negative else cents


@bp.route("/pending/<int:entry_id>", methods=["GET", "POST"])
@login_required
def edit_pending(entry_id):
    """Fix an entry before confirming it: date, amount, description, unit (and a cost's category)."""
    _board_only()
    entry = _waiting_entry(entry_id)
    if entry is None:
        return _back()
    units = db.session.scalars(db.select(Unit).order_by(Unit.number)).all()
    errors = []
    if request.method == "POST":
        try:
            when = parse_date(request.form.get("entry_date"), _("Date"))
        except ValueError as exc:
            errors.append(str(exc))
        try:
            amount = _signed_amount(request.form.get("amount"))
            if entry.kind == "expense":  # the form shows a cost as money spent, like the Costs panel
                amount = -amount
        except ValueError:
            errors.append(_("Enter a valid amount."))
        description = request.form.get("description", "").strip()[:255]
        unit = None
        if entry.kind != "expense":
            raw = request.form.get("unit_id", "")
            unit = db.session.get(Unit, int(raw)) if raw.isdigit() else None
            if unit is None:
                errors.append(_("Choose a unit."))
        if entry.kind != "payment" and not description:
            errors.append(_("Description is required."))
        if not errors:
            entry.entry_date, entry.amount_cents, entry.description = when, amount, description or None
            fields = dict(entry.fields or {})
            if unit is not None:
                entry.unit_id = unit.id
            if entry.kind == "charge" and fields.get("period"):
                fields["period"] = when.strftime("%Y-%m")
            if entry.kind == "expense" and request.form.get("category") in COST_CATEGORIES:
                fields["category"] = request.form["category"]
            entry.fields = fields
            if request.form.get("then") == "confirm":
                try:
                    pending.confirm(entry, current_user)
                except pending.Clash:
                    db.session.commit()
                    flash(_("Saved, but not confirmed: the unit already has that charge for that month."), "error")
                    return _back()
                db.session.commit()
                flash(_("Entry saved, confirmed and added to the books."), "success")
            else:
                db.session.commit()
                flash(_("Entry saved. It is still waiting for confirmation."), "success")
            return _back()
        for e in errors:
            flash(e, "error")
    return render_template("billing/pending_form.html", entry=entry, units=units, categories=COST_CATEGORIES,
                           kinds=pending.KIND_LABELS, sources=pending.SOURCE_LABELS)
