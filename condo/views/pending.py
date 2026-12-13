"""Accounting › To confirm: entries the app added on its own, waiting for a board member.

Any board member can confirm, edit then confirm, or reject an entry; each decision is stamped
with their name and email. Accounting staff can look but not decide.
"""
from flask import abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import pending
from ..extensions import db
from ..i18n import gettext as _, ngettext
from ..models import COST_CATEGORIES, PendingEntry, Unit
from ..utils import parse_date, parse_money
from .billing import bp


def _can_view():
    return current_user.is_admin or current_user.can("accounting")


def _board_only():
    if not current_user.is_admin:
        abort(403)


@bp.route("/to-confirm")
@login_required
def to_confirm():
    if not _can_view():
        abort(403)
    entries = db.session.scalars(pending.waiting().order_by(PendingEntry.entry_date, PendingEntry.id)).all()
    decided = db.session.scalars(db.select(PendingEntry).where(PendingEntry.status != "pending")
                                 .order_by(PendingEntry.decided_at.desc(), PendingEntry.id.desc()).limit(100)).all()
    return render_template("billing/to_confirm.html", entries=entries, decided=decided,
                           kinds=pending.KIND_LABELS, sources=pending.SOURCE_LABELS, can_decide=current_user.is_admin)


def _selected():
    ids = [int(x) for x in request.form.getlist("entry") if x.isdigit()]
    if not ids:
        return []
    return db.session.scalars(pending.waiting().where(PendingEntry.id.in_(ids))
                              .order_by(PendingEntry.entry_date, PendingEntry.id)).all()


@bp.route("/to-confirm/confirm", methods=["POST"])
@login_required
def confirm_entries():
    _board_only()
    entries = _selected()
    if not entries:
        flash(_("Select at least one entry."), "error")
        return redirect(url_for("billing.to_confirm"))
    done, clashes = 0, []
    for entry in entries:
        try:
            pending.confirm(entry, current_user)  # a clash is found before anything is written
            done += 1
        except pending.Clash:
            clashes.append(entry)
    db.session.commit()
    if done:
        flash(ngettext("%(num)s entry confirmed and added to the books.",
                       "%(num)s entries confirmed and added to the books.", done), "success")
    for entry in clashes:
        flash(_("Unit %(unit)s already has a %(kind)s charge for %(period)s, so this one was not added. "
                "Reject it, or remove the other charge first.", unit=entry.unit.number if entry.unit else "—",
                kind=(entry.fields or {}).get("kind", ""), period=(entry.fields or {}).get("period", "")), "error")
    return redirect(url_for("billing.to_confirm"))


@bp.route("/to-confirm/reject", methods=["POST"])
@login_required
def reject_entries():
    _board_only()
    entries = _selected()
    if not entries:
        flash(_("Select at least one entry."), "error")
        return redirect(url_for("billing.to_confirm"))
    for entry in entries:
        pending.reject(entry, current_user)
    db.session.commit()
    flash(ngettext("%(num)s entry rejected; it will not be added to the books.",
                   "%(num)s entries rejected; they will not be added to the books.", len(entries)), "success")
    return redirect(url_for("billing.to_confirm"))


def _signed_amount(raw):
    """Amounts here may be negative (a credit, a refund)."""
    text = (raw or "").strip()
    negative = text.startswith("-") or text.startswith("−")
    cents = parse_money(text.lstrip("-−").strip())
    return -cents if negative else cents


@bp.route("/to-confirm/<int:entry_id>", methods=["GET", "POST"])
@login_required
def edit_pending(entry_id):
    """Fix an entry before confirming it: date, amount, description, unit (and a cost's category)."""
    _board_only()
    entry = db.session.get(PendingEntry, entry_id) or abort(404)
    if entry.status != "pending":
        flash(_("This entry was already decided."), "info")
        return redirect(url_for("billing.to_confirm"))
    units = db.session.scalars(db.select(Unit).order_by(Unit.number)).all()
    errors = []
    if request.method == "POST":
        try:
            when = parse_date(request.form.get("entry_date"), _("Date"))
        except ValueError as exc:
            errors.append(str(exc))
        try:
            amount = _signed_amount(request.form.get("amount"))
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
                    return redirect(url_for("billing.to_confirm"))
                db.session.commit()
                flash(_("Entry saved, confirmed and added to the books."), "success")
            else:
                db.session.commit()
                flash(_("Entry saved. It is still waiting for confirmation."), "success")
            return redirect(url_for("billing.to_confirm"))
        for e in errors:
            flash(e, "error")
    return render_template("billing/pending_form.html", entry=entry, units=units, categories=COST_CATEGORIES,
                           kinds=pending.KIND_LABELS, sources=pending.SOURCE_LABELS)
