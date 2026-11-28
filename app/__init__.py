"""道具复位网页 —— Flask 应用工厂与全部路由。"""
from __future__ import annotations

import os

import click
from flask import (Flask, abort, flash, redirect, render_template, request,
                   url_for)

from . import services as svc
from .db import close_db, get_db, init_db


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-secret-change-me"),
        DATABASE=os.environ.get(
            "DATABASE_PATH",
            os.path.join(app.instance_path, "props.sqlite"),
        ),
    )
    if test_config:
        app.config.update(test_config)

    os.makedirs(os.path.dirname(app.config["DATABASE"]), exist_ok=True)
    app.teardown_appcontext(close_db)

    app.cli.add_command(_init_db_cmd)
    app.cli.add_command(_seed_cmd)
    _register_routes(app)
    _register_error_handlers(app)
    return app


@click.command("init-db")
def _init_db_cmd() -> None:
    """建表（幂等）。"""
    init_db(get_db())
    click.echo("数据库已初始化。")


@click.command("seed-demo")
@click.pass_context
def _seed_cmd(ctx) -> None:
    """写入演示数据（幂等：重复执行不会重复插入）。"""
    from .seed import seed_demo

    init_db(get_db())
    seed_demo(get_db())
    click.echo("演示数据已写入。")


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(svc.ServiceError)
    def _on_service_error(err: svc.ServiceError):
        flash(str(err), "error")
        return redirect(request.referrer or url_for("index"))

    @app.errorhandler(404)
    def _on_404(err):
        return render_template("error.html", message="页面或对象不存在。"), 404


def _register_routes(app: Flask) -> None:
    @app.route("/")
    def index():
        active = svc.active_session()
        if active is None:
            return render_template(
                "index.html",
                shots=svc.list_shots(),
                active=None,
            )
        return redirect(url_for("session_detail", session_id=active["id"]))

    # ---- 道具 -------------------------------------------------------------
    @app.route("/props", methods=["GET", "POST"])
    def props():
        if request.method == "POST":
            svc.create_prop(
                request.form.get("code", ""),
                request.form.get("name", ""),
                request.form.get("initial_state", ""),
            )
            flash("道具已录入，现场账按初始状态起账。", "ok")
            return redirect(url_for("props"))
        return render_template("props.html", props=svc.list_props())

    @app.route("/props/<int:prop_id>/correct", methods=["POST"])
    def prop_correct(prop_id: int):
        svc.update_prop_initial(
            prop_id,
            request.form.get("name", ""),
            request.form.get("initial_state", ""),
        )
        flash("剧本/录入已更正；现场状态未改动。", "ok")
        return redirect(url_for("prop_timeline", prop_id=prop_id))

    # 更正镜尾时只看与该道具有关的分镜
    @app.route("/props/<int:prop_id>")
    def prop_timeline(prop_id: int):
        prop = svc.get_prop(prop_id)
        return render_template(
            "prop_timeline.html",
            prop=prop,
            related=svc.shots_touching_prop(prop_id),
        )

    @app.route("/props/<int:prop_id>/shot/<int:shot_id>", methods=["POST"])
    def shot_prop_correct(prop_id: int, shot_id: int):
        svc.upsert_shot_prop(
            shot_id, prop_id,
            request.form.get("end_state", ""),
            request.form.get("note", ""),
        )
        flash("镜尾变化已更正；现场状态未改动。", "ok")
        return redirect(url_for("prop_timeline", prop_id=prop_id))

    # ---- 剧本：分镜 -------------------------------------------------------
    @app.route("/script", methods=["GET", "POST"])
    def script():
        if request.method == "POST":
            svc.create_shot(
                request.form.get("seq", ""),
                request.form.get("code", ""),
                request.form.get("title", ""),
                request.form.get("synopsis", ""),
            )
            flash("分镜已录入。", "ok")
            return redirect(url_for("script"))
        return render_template(
            "script.html",
            shots=svc.list_shots(),
            props=svc.list_props(),
        )

    @app.route("/shots/<int:shot_id>", methods=["GET", "POST"])
    def shot_detail(shot_id: int):
        shot = svc.get_shot(shot_id)
        if request.method == "POST":
            svc.upsert_shot_prop(
                shot_id,
                int(request.form["prop_id"]),
                request.form.get("end_state", ""),
                request.form.get("note", ""),
            )
            flash("镜尾变化已保存；现场状态未改动。", "ok")
            return redirect(url_for("shot_detail", shot_id=shot_id))
        return render_template(
            "shot_detail.html",
            shot=shot,
            rows=svc.list_shot_props(shot_id),
            props=svc.list_props(),
        )

    # ---- 现场：拍次与复位 -------------------------------------------------
    @app.route("/sessions/open/<int:shot_id>", methods=["POST"])
    def session_open(shot_id: int):
        sess = svc.open_session(shot_id)
        flash(f"已选镜立账（拍次 #{sess['id']}），请逐件复位。", "ok")
        return redirect(url_for("session_detail", session_id=sess["id"]))

    @app.route("/sessions/<int:session_id>")
    def session_detail(session_id: int):
        sess = _require_session(session_id)
        shot = svc.get_shot(sess["shot_id"])
        all_rows = svc.shot_prop_states(shot["id"])
        mismatches = [r for r in all_rows
                      if r["site_state"] != r["expected_state"]]
        reports = {r["prop_id"]: r for r in svc.session_reports(session_id)}
        return render_template(
            "session.html",
            sess=sess, shot=shot,
            all_rows=all_rows,
            mismatches=mismatches,
            reports=reports,
            sessions=svc.list_sessions(),
        )

    @app.route("/sessions/<int:session_id>/reset", methods=["POST"])
    def reset_register(session_id: int):
        svc.register_reset(
            session_id,
            int(request.form["prop_id"]),
            request.form.get("reported_state", ""),
        )
        flash("复位已登记并写入现场账。", "ok")
        return redirect(url_for("session_detail", session_id=session_id))

    @app.route("/sessions/<int:session_id>/start", methods=["POST"])
    def session_start(session_id: int):
        svc.start_session(session_id)
        flash("已开拍：复位暂停，镜尾变化已按开拍时剧本冻结。", "ok")
        return redirect(url_for("session_detail", session_id=session_id))

    @app.route("/sessions/<int:session_id>/finish", methods=["POST"])
    def session_finish(session_id: int):
        svc.finish_session(session_id)
        flash("本镜拍完，已按开拍时记下的镜尾变化更新现场账。", "ok")
        return redirect(url_for("index"))

    @app.route("/sessions/<int:session_id>/cancel", methods=["POST"])
    def session_cancel(session_id: int):
        svc.cancel_session(session_id)
        flash("布置账已撤销，现场账未受影响。", "ok")
        return redirect(url_for("index"))

    @app.route("/sessions")
    def session_list():
        return render_template("sessions.html", sessions=svc.list_sessions(50))


def _require_session(session_id: int):
    row = get_db().execute(
        "SELECT * FROM session WHERE id = ?", (session_id,)
    ).fetchone()
    if row is None:
        abort(404)
    return row
