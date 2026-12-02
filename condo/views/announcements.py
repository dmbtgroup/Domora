from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db
from ..models import Announcement, Unit, User
from ..utils import permission_required
from ..i18n import gettext as _, lazy_gettext as _l

bp = Blueprint("announcements", __name__, url_prefix="/announcements")


GROUPS = {"owners": _l("Owners"), "tenants": _l("Tenants"), "board": _l("Board"), "staff": _l("Staff")}


def visible_notices(user=None, limit=None):
    """Newest first (pinned on top), only the ones this person may see."""
    user = user or current_user
    items = db.session.scalars(
        db.select(Announcement).order_by(Announcement.pinned.desc(), Announcement.created_at.desc())).all()
    items = [a for a in items if a.visible_to(user)]
    return items[:limit] if limit else items


def audience_label(item):
    """Short "who it went to", for the board: Owners · Unit 202 · Marie Tremblay."""
    if item.for_everyone:
        return ""
    a = item.audience
    parts = [str(GROUPS[g]) for g in GROUPS if g in (a.get("groups") or ())]
    if a.get("units"):
        units = db.session.scalars(db.select(Unit.number).where(Unit.id.in_(a["units"])).order_by(Unit.number)).all()
        parts += [_("Unit %(number)s", number=n) for n in units]
    if a.get("people"):
        parts += db.session.scalars(db.select(User.name).where(User.id.in_(a["people"])).order_by(User.name)).all()
    return " · ".join(parts)


@bp.app_context_processor
def _helpers():
    return {"notice_audience": audience_label}


@bp.route("/")
@login_required
def index():
    return render_template("announcements/index.html", items=visible_notices())


def _people():
    return db.session.scalars(db.select(User).where(User.active.is_(True)).order_by(User.name)).all()


def _units():
    return db.session.scalars(db.select(Unit).order_by(Unit.number)).all()


def _render(item, form, status=200):
    return render_template("announcements/form.html", item=item, form=form, groups=GROUPS, units=_units(),
                           people=_people()), status


def _form_of(item):
    a = item.audience or {}
    return {"title": item.title, "body": item.body, "pinned": item.pinned,
            "send_to": "everyone" if item.for_everyone else "choose", "groups": a.get("groups") or [],
            "units": [str(i) for i in a.get("units") or []], "people": [str(i) for i in a.get("people") or []]}


def _chosen_form():
    f = request.form
    return {"title": f.get("title", ""), "body": f.get("body", ""), "pinned": f.get("pinned"),
            "send_to": f.get("send_to", "everyone"), "groups": f.getlist("groups"), "units": f.getlist("units"),
            "people": f.getlist("people")}


def _ids(values, model):
    ids = {int(v) for v in values if str(v).isdigit()}
    return sorted(db.session.scalars(db.select(model.id).where(model.id.in_(ids))).all()) if ids else []


def _save(item):
    title = request.form.get("title", "").strip()
    body = request.form.get("body", "").strip()
    if not title or not body:
        flash(_("Title and message are both required."), "error")
        return False
    audience = None
    if request.form.get("send_to") == "choose":
        audience = {"groups": [g for g in GROUPS if g in request.form.getlist("groups")],
                    "units": _ids(request.form.getlist("units"), Unit),
                    "people": _ids(request.form.getlist("people"), User)}
        if not any(audience.values()):
            flash(_("Choose who receives this notice."), "error")
            return False
    item.title, item.body = title, body
    item.pinned = bool(request.form.get("pinned"))
    item.audience = audience
    return True


def _tell(item, users):
    from .. import notify
    notify.send(users, _l("New notice: %(item)s", item=item.title), url=url_for("announcements.index"),
                body=item.body[:300], kind="notice")


@bp.route("/new", methods=["GET", "POST"])
@permission_required("notices")
def new():
    item = Announcement()
    if request.method == "POST":
        if _save(item):
            item.author_id = current_user.id
            db.session.add(item)
            from .. import notify
            _tell(item, [u for u in notify.everyone() if item.reaches(u)])
            db.session.commit()
            flash(_("Announcement posted."), "success")
            return redirect(url_for("announcements.index"))
        return _render(item, _chosen_form(), 400)
    return _render(item, {"send_to": "everyone"})


@bp.route("/<int:item_id>/edit", methods=["GET", "POST"])
@permission_required("notices")
def edit(item_id):
    item = db.session.get(Announcement, item_id) or abort(404)
    if request.method == "POST":
        from .. import notify
        before = {u.id for u in notify.everyone() if item.reaches(u)}
        if _save(item):
            _tell(item, [u for u in notify.everyone() if item.reaches(u) and u.id not in before])  # only people just added
            db.session.commit()
            flash(_("Announcement updated."), "success")
            return redirect(url_for("announcements.index"))
        return _render(item, _chosen_form(), 400)
    return _render(item, _form_of(item))


@bp.route("/<int:item_id>/delete", methods=["POST"])
@permission_required("notices")
def delete(item_id):
    item = db.session.get(Announcement, item_id) or abort(404)
    db.session.delete(item)
    db.session.commit()
    flash(_("Announcement deleted."), "success")
    return redirect(url_for("announcements.index"))
