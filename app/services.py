"""业务服务层：剧本/道具/现场账/拍次/复位的全部规则集中于此。"""
from __future__ import annotations

import sqlite3

from .db import get_db


class ServiceError(Exception):
    """可向用户展示的业务规则错误（HTTP 400）。"""


def db() -> sqlite3.Connection:
    return get_db()


# ---------------------------------------------------------------------------
# 道具
# ---------------------------------------------------------------------------
def create_prop(code: str, name: str, initial_state: str) -> int:
    code, name, initial_state = _clean(code), _clean(name), _clean(initial_state)
    if not code or not name or not initial_state:
        raise ServiceError("道具编号、名称和初始状态都不能为空。")
    conn = db()
    try:
        cur = conn.execute(
            "INSERT INTO prop (code, name, initial_state) VALUES (?, ?, ?)",
            (code, name, initial_state),
        )
    except sqlite3.IntegrityError as exc:
        raise ServiceError(f"道具编号 {code} 已存在。") from exc
    prop_id = cur.lastrowid
    # 现场从初始状态起账
    conn.execute(
        "INSERT INTO site_state (prop_id, state) VALUES (?, ?)",
        (prop_id, initial_state),
    )
    conn.commit()
    return prop_id


def list_props() -> list[sqlite3.Row]:
    return db().execute(
        """
        SELECT p.*, ss.state AS site_state
          FROM prop p
          JOIN site_state ss ON ss.prop_id = p.id
         ORDER BY p.id
        """
    ).fetchall()


def get_prop(prop_id: int) -> sqlite3.Row:
    row = db().execute("SELECT * FROM prop WHERE id = ?", (prop_id,)).fetchone()
    if row is None:
        raise ServiceError("道具不存在。")
    return row


def update_prop_initial(prop_id: int, name: str, initial_state: str) -> None:
    """剧本/录入更正：只改初始状态与名称，绝不动现场账。"""
    get_prop(prop_id)
    name, initial_state = _clean(name), _clean(initial_state)
    if not name or not initial_state:
        raise ServiceError("名称和初始状态不能为空。")
    conn = db()
    conn.execute(
        "UPDATE prop SET name = ?, initial_state = ? WHERE id = ?",
        (name, initial_state, prop_id),
    )
    conn.commit()


# ---------------------------------------------------------------------------
# 分镜
# ---------------------------------------------------------------------------
def create_shot(seq: int, code: str, title: str, synopsis: str = "") -> int:
    code = _clean(code)
    if not code:
        raise ServiceError("分镜编号不能为空。")
    try:
        seq = int(seq)
    except (TypeError, ValueError) as exc:
        raise ServiceError("剧情序号必须是整数。") from exc
    conn = db()
    try:
        cur = conn.execute(
            "INSERT INTO shot (seq, code, title, synopsis) VALUES (?, ?, ?, ?)",
            (seq, code, _clean(title), _clean(synopsis)),
        )
    except sqlite3.IntegrityError as exc:
        raise ServiceError("剧情序号或分镜编号重复。") from exc
    conn.commit()
    return cur.lastrowid


def list_shots() -> list[sqlite3.Row]:
    return db().execute("SELECT * FROM shot ORDER BY seq, id").fetchall()


def get_shot(shot_id: int) -> sqlite3.Row:
    row = db().execute("SELECT * FROM shot WHERE id = ?", (shot_id,)).fetchone()
    if row is None:
        raise ServiceError("分镜不存在。")
    return row


def list_shot_props(shot_id: int) -> list[sqlite3.Row]:
    return db().execute(
        """
        SELECT sp.*, p.code AS prop_code, p.name AS prop_name,
               p.initial_state
          FROM shot_prop sp
          JOIN prop p ON p.id = sp.prop_id
         WHERE sp.shot_id = ?
         ORDER BY p.code
        """,
        (shot_id,),
    ).fetchall()


def upsert_shot_prop(shot_id: int, prop_id: int, end_state: str,
                     note: str = "") -> None:
    """录入/更正某镜中某道具的镜尾变化。只动剧本数据，不碰现场状态。"""
    get_shot(shot_id)
    get_prop(prop_id)
    end_state = _clean(end_state)
    if not end_state:
        raise ServiceError("镜尾状态不能为空。")
    conn = db()
    conn.execute(
        """
        INSERT INTO shot_prop (shot_id, prop_id, end_state, note)
        VALUES (?, ?, ?, ?)
        ON CONFLICT (shot_id, prop_id) DO UPDATE
          SET end_state = excluded.end_state, note = excluded.note
        """,
        (shot_id, prop_id, end_state, _clean(note)),
    )
    conn.commit()


def shots_touching_prop(prop_id: int) -> list[sqlite3.Row]:
    """更正镜尾时只访问与该道具有关的分镜（不扫全量分镜/其他道具记录）。"""
    get_prop(prop_id)
    return db().execute(
        """
        SELECT s.*, sp.end_state, sp.note
          FROM shot_prop sp
          JOIN shot s ON s.id = sp.shot_id
         WHERE sp.prop_id = ?
         ORDER BY s.seq
        """,
        (prop_id,),
    ).fetchall()


# ---------------------------------------------------------------------------
# 现场账与“应有状态”
# ---------------------------------------------------------------------------
# 每件用到的道具，只取该镜之前最后一条较早的镜尾状态记录（LIMIT 1），
# 查不到则回落到道具的初始状态。
EXPECTED_SELECT = """
    SELECT p.id   AS prop_id,
           p.code AS prop_code,
           p.name AS prop_name,
           p.initial_state,
           ss.state AS site_state,
           COALESCE(
               (SELECT sp2.end_state
                  FROM shot_prop sp2
                 WHERE sp2.prop_id = p.id
                   AND sp2.shot_id < :shot_id
                 ORDER BY sp2.shot_id DESC
                 LIMIT 1),
               p.initial_state
           ) AS expected_state
      FROM shot_prop sp
      JOIN prop p       ON p.id = sp.prop_id
      JOIN site_state ss ON ss.prop_id = p.id
     WHERE sp.shot_id = :shot_id
"""


def shot_prop_states(shot_id: int) -> list[sqlite3.Row]:
    """该镜用到的每件道具：现场状态 + 按剧情推算的应有状态。"""
    get_shot(shot_id)
    return db().execute(EXPECTED_SELECT, {"shot_id": shot_id}).fetchall()


def mismatched_props(shot_id: int) -> list[sqlite3.Row]:
    """网页只列现场状态与应有状态不符的道具。"""
    get_shot(shot_id)
    return db().execute(
        f"SELECT * FROM ({EXPECTED_SELECT}) "
        "WHERE site_state <> expected_state ORDER BY prop_code",
        {"shot_id": shot_id},
    ).fetchall()


# ---------------------------------------------------------------------------
# 拍次（一次只拍一镜）
# ---------------------------------------------------------------------------
def active_session() -> sqlite3.Row | None:
    """当前进行中的拍次（preparing/shooting），全局至多一个。"""
    return db().execute(
        "SELECT * FROM session WHERE status IN ('preparing', 'shooting') "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()


def open_session(shot_id: int) -> sqlite3.Row:
    """选一镜、立账开一个布置中的拍次。"""
    get_shot(shot_id)
    if active_session() is not None:
        raise ServiceError("已有进行中的拍次，一次只能拍一镜，请先处理完。")
    conn = db()
    cur = conn.execute(
        "INSERT INTO session (shot_id, status) VALUES (?, 'preparing')",
        (shot_id,),
    )
    conn.commit()
    return conn.execute("SELECT * FROM session WHERE id = ?",
                        (cur.lastrowid,)).fetchone()


def cancel_session(session_id: int) -> None:
    """放弃尚未开拍的布置账（在拍与已入账的拍次不可撤销）。"""
    sess = _get_session(session_id)
    if sess["status"] != "preparing":
        raise ServiceError("只有布置中、尚未开拍的拍次可以撤销。")
    conn = db()
    conn.execute("DELETE FROM reset_report WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM session WHERE id = ?", (session_id,))
    conn.commit()


def start_session(session_id: int) -> None:
    """道具全部就位才可开拍；开拍即冻结镜尾变化并暂停复位。"""
    sess = _get_session(session_id)
    if sess["status"] != "preparing":
        raise ServiceError("该拍次不在布置中，不能开拍。")
    rows = shot_prop_states(sess["shot_id"])
    if not rows:
        raise ServiceError("该分镜没有录入任何道具，无法开拍。")
    bad = [r for r in rows if r["site_state"] != r["expected_state"]]
    if bad:
        names = "、".join(r["prop_name"] for r in bad)
        raise ServiceError(f"还有道具未就位：{names}。全部复位后才能开拍。")
    conn = db()
    # 冻结开拍时剧本中的镜尾变化，之后改稿不影响本拍次入账
    conn.execute(
        """
        INSERT INTO session_snapshot (session_id, prop_id, end_state)
        SELECT ?, sp.prop_id, sp.end_state
          FROM shot_prop sp WHERE sp.shot_id = ?
        """,
        (session_id, sess["shot_id"]),
    )
    conn.execute(
        "UPDATE session SET status = 'shooting', started_at = datetime('now') "
        "WHERE id = ?",
        (session_id,),
    )
    conn.commit()


def finish_session(session_id: int) -> None:
    """拍完：按开拍时记下的镜尾变化更新现场账，拍次入账。"""
    sess = _get_session(session_id)
    if sess["status"] != "shooting":
        raise ServiceError("该拍次不在拍摄中，不能完成入账。")
    conn = db()
    conn.execute(
        """
        UPDATE site_state
           SET state = (SELECT snap.end_state
                          FROM session_snapshot snap
                         WHERE snap.session_id = ?
                           AND snap.prop_id = site_state.prop_id),
               updated_at = datetime('now')
         WHERE prop_id IN (SELECT prop_id FROM session_snapshot
                            WHERE session_id = ?)
        """,
        (session_id, session_id),
    )
    conn.execute(
        "UPDATE session SET status = 'done', finished_at = datetime('now') "
        "WHERE id = ?",
        (session_id,),
    )
    conn.commit()


def list_sessions(limit: int = 20) -> list[sqlite3.Row]:
    return db().execute(
        """
        SELECT se.*, s.code AS shot_code, s.seq AS shot_seq, s.title
          FROM session se JOIN shot s ON s.id = se.shot_id
         ORDER BY se.id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()


# ---------------------------------------------------------------------------
# 复位登记
# ---------------------------------------------------------------------------
def register_reset(session_id: int, prop_id: int,
                   reported_state: str) -> sqlite3.Row:
    """布置员逐件登记复位实况；同一拍次同道具只登记一次，不可覆盖。"""
    sess = _get_session(session_id)
    if sess["status"] != "preparing":
        raise ServiceError("在拍或已入账的拍次暂停复位登记。")
    reported_state = _clean(reported_state)
    if not reported_state:
        raise ServiceError("复位后的实况状态不能为空。")
    rows = shot_prop_states(sess["shot_id"])
    match = next((r for r in rows if r["prop_id"] == prop_id), None)
    if match is None:
        raise ServiceError("该道具不在本镜的道具清单中。")
    conn = db()
    # 同一拍次同道具只登记一次：先判重复，保证“报完即入账、再报不能覆盖”
    # 优先于“已一致无需登记”，即便第一次报的就是应有状态也不能重报。
    already = conn.execute(
        "SELECT 1 FROM reset_report WHERE session_id = ? AND prop_id = ?",
        (session_id, prop_id),
    ).fetchone()
    if already is not None:
        raise ServiceError(
            "该道具在本拍次已登记过复位；同一拍次报完即入账，"
            "不能再报覆盖。"
        )
    if match["site_state"] == match["expected_state"]:
        raise ServiceError("该道具现场已与应有状态一致，无需复位登记。")
    try:
        conn.execute(
            """
            INSERT INTO reset_report
                (session_id, prop_id, expected_state, reported_state)
            VALUES (?, ?, ?, ?)
            """,
            (session_id, prop_id, match["expected_state"], reported_state),
        )
    except sqlite3.IntegrityError as exc:
        raise ServiceError(
            "该道具在本拍次已登记过复位；同一拍次报完即入账，"
            "不能再报覆盖。"
        ) from exc
    conn.execute(
        "UPDATE site_state SET state = ?, updated_at = datetime('now') "
        "WHERE prop_id = ?",
        (reported_state, prop_id),
    )
    conn.commit()
    return conn.execute("SELECT * FROM reset_report WHERE session_id = ? "
                        "AND prop_id = ?", (session_id, prop_id)).fetchone()


def session_reports(session_id: int) -> list[sqlite3.Row]:
    return db().execute(
        """
        SELECT rr.*, p.code AS prop_code, p.name AS prop_name
          FROM reset_report rr JOIN prop p ON p.id = rr.prop_id
         WHERE rr.session_id = ? ORDER BY rr.id
        """,
        (session_id,),
    ).fetchall()


# ---------------------------------------------------------------------------
def _get_session(session_id: int) -> sqlite3.Row:
    row = db().execute("SELECT * FROM session WHERE id = ?",
                       (session_id,)).fetchone()
    if row is None:
        raise ServiceError("拍次不存在。")
    return row


def _clean(value: str | None) -> str:
    return (value or "").strip()
