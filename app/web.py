"""页面路由。所有写操作都走 domain，页面本身不做状态推断。"""

from __future__ import annotations

from flask import (
    Blueprint,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from . import domain
from .db import get_db

bp = Blueprint("web", __name__)


@bp.app_errorhandler(domain.DomainError)
def handle_domain_error(err: domain.DomainError):
    if _wants_json():
        return jsonify({"ok": False, "code": err.code, "error": err.message}), err.status
    return (
        render_template(
            "error.html", code=err.code, message=err.message, status=err.status
        ),
        err.status,
    )


def _wants_json() -> bool:
    return request.path.startswith("/api/")


# --------------------------------------------------------------------------
# 首页
# --------------------------------------------------------------------------


@bp.get("/")
def index():
    data = domain.site_state(get_db())
    return render_template("index.html", **data)


# --------------------------------------------------------------------------
# 道具（剧本初始状态 + 现场账）
# --------------------------------------------------------------------------


@bp.get("/props")
def props():
    return render_template("props.html", props=domain.list_props(get_db()))


@bp.post("/props")
def prop_create():
    db = get_db()
    prop_id = domain.create_prop(
        db,
        request.form.get("name", ""),
        request.form.get("initial_state", ""),
        request.form.get("notes", ""),
    )
    flash("道具已入册，现场账从初始状态起。", "ok")
    return redirect(url_for("web.props") + f"#prop-{prop_id}")


@bp.post("/props/<int:prop_id>/edit")
def prop_update(prop_id: int):
    db = get_db()
    domain.update_prop(
        db,
        prop_id,
        name=request.form.get("name"),
        initial_state=request.form.get("initial_state"),
        notes=request.form.get("notes"),
    )
    flash("剧本已更正；现场状态不受影响。", "ok")
    return redirect(url_for("web.props") + f"#prop-{prop_id}")


# --------------------------------------------------------------------------
# 分镜
# --------------------------------------------------------------------------


@bp.get("/shots/new")
def shot_new():
    return render_template(
        "shot_form.html",
        shot=None,
        props=domain.list_props(get_db()),
        selected={},
        changes={},
    )


@bp.post("/shots")
def shot_create():
    db = get_db()
    prop_ids, changes = _parse_script_form()
    shot_id = domain.create_shot(
        db,
        story_no=_int_field("story_no"),
        title=request.form.get("title", ""),
        notes=request.form.get("notes", ""),
        prop_ids=prop_ids,
        changes=changes,
    )
    flash("分镜已入剧本。", "ok")
    return redirect(url_for("web.shot_detail", shot_id=shot_id))


@bp.get("/shots/<int:shot_id>")
def shot_detail(shot_id: int):
    db = get_db()
    overview = domain.expected_for_shot(db, shot_id)
    active = domain.get_active_take(db)
    history = domain.get_shot_script(db, shot_id)
    resets = [
        dict(r)
        for r in db.execute(
            "SELECT prop_name, expected_state, actual_state, matched, created_at"
            " FROM resets WHERE shot_id=? ORDER BY id DESC LIMIT 30",
            (shot_id,),
        )
    ]
    return render_template(
        "shot_detail.html",
        overview=overview,
        active_take=active,
        script=history,
        resets=resets,
    )


@bp.get("/shots/<int:shot_id>/edit")
def shot_edit(shot_id: int):
    db = get_db()
    script = domain.get_shot_script(db, shot_id)
    return render_template(
        "shot_form.html",
        shot=script,
        props=domain.list_props(db),
        selected={p["id"] for p in script["props"]},
        changes={p["id"]: p["end_change"] for p in script["props"] if p["end_change"]},
    )


@bp.post("/shots/<int:shot_id>/edit")
def shot_update(shot_id: int):
    db = get_db()
    prop_ids, changes = _parse_script_form()
    result = domain.update_shot_script(
        db,
        shot_id,
        story_no=_int_field("story_no"),
        title=request.form.get("title", ""),
        notes=request.form.get("notes", ""),
        prop_ids=prop_ids,
        changes=changes,
    )
    flash("剧本已更正；现场账未改动。", "ok")
    if result["impacted_shots"]:
        names = "、".join(
            f"第{s['story_no']}镜" for s in result["impacted_shots"]
        )
        flash(f"受本次更正影响、需重新核对的后续分镜：{names}", "warn")
    return redirect(url_for("web.shot_detail", shot_id=shot_id))


def _int_field(name: str) -> int:
    try:
        return int(request.form.get(name, "").strip())
    except (TypeError, ValueError):
        raise domain.DomainError("剧情编号必须是整数")


def _parse_script_form() -> tuple[list[int], dict[int, str]]:
    prop_ids = [int(x) for x in request.form.getlist("prop_ids") if x.strip()]
    changes: dict[int, str] = {}
    for pid in prop_ids:
        state = request.form.get(f"end_change_{pid}", "").strip()
        if state:
            changes[pid] = state
    return prop_ids, changes


# --------------------------------------------------------------------------
# 现场：复位 / 开拍 / 拍完
# --------------------------------------------------------------------------


@bp.post("/shots/<int:shot_id>/reset")
def register_reset(shot_id: int):
    db = get_db()
    result = domain.register_reset(
        db,
        shot_id,
        int(request.form.get("prop_id", "0")),
        request.form.get("actual_state", ""),
    )
    if result["matched"]:
        flash(f"已复位：现场与应有状态一致（{result['expected_state']}）。", "ok")
    else:
        flash(
            f"已登记实况“{result['actual_state']}”，但应有状态是“{result['expected_state']}”，仍未就位。",
            "warn",
        )
    return redirect(url_for("web.shot_detail", shot_id=shot_id))


@bp.post("/shots/<int:shot_id>/start")
def start_take(shot_id: int):
    db = get_db()
    take = domain.start_take(db, shot_id)
    flash(f"第 {take['shot_story_no']} 镜已开拍，复位登记暂停。", "ok")
    return redirect(url_for("web.take_detail", token=take["token"]))


@bp.get("/takes/<token>")
def take_detail(token: str):
    db = get_db()
    take = domain.get_take(db, token)
    return render_template(
        "take_detail.html",
        take=take,
        active_take=domain.get_active_take(db),
    )


@bp.post("/takes/<token>/finish")
def finish_take(token: str):
    db = get_db()
    take = domain.finish_take(db, token)
    if take.get("duplicate"):
        flash("这一拍次早已入账；本次重报已忽略，现场账未被覆盖。", "warn")
    else:
        flash("拍完入账完成，现场账已按开拍时的镜尾变化更新。", "ok")
    return redirect(url_for("web.take_detail", token=token))


# --------------------------------------------------------------------------
# 只读 JSON（核对用；写操作请走页面表单）
# --------------------------------------------------------------------------


@bp.get("/api/state")
def api_state():
    return jsonify(domain.site_state(get_db()))


@bp.get("/api/shots/<int:shot_id>/expected")
def api_expected(shot_id: int):
    return jsonify(domain.expected_for_shot(get_db(), shot_id))
