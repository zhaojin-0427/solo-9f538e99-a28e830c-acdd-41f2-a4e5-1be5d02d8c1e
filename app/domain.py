"""道具复位台领域逻辑。

三条账必须分清：
  * 剧本：props.initial_state / shot_props / shot_changes
  * 现场账：ledger（唯一事实来源）
  * 拍次：takes / take_changes（开拍瞬间的镜尾变化快照）

规则要点：
  - 查一镜的应有状态 = 剧情编号严格小于该镜的、该道具最后一条镜尾变化；
    没有则用初始状态。每件道具最多各读一条变化记录。
  - 剧本更正只改剧本表，绝不写 ledger。
  - 复位登记写 ledger；有 active 拍次时一律拒绝。
  - 开拍要求该镜道具全部与应有状态一致；一次只允许一个 active 拍次。
  - 拍完只按开拍快照入账；同一 token 重复上报是幂等的，绝不二次入账。
"""

from __future__ import annotations

import secrets
import sqlite3
from typing import Any, Iterable

from .db import Tx, log_event, now_iso

SEP = "\x1f"


class DomainError(Exception):
    def __init__(self, message: str, *, status: int = 400, code: str = "invalid"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


# --------------------------------------------------------------------------
# 读取
# --------------------------------------------------------------------------


def list_props(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT p.id, p.name, p.initial_state, p.notes,
               COALESCE(l.state, p.initial_state) AS site_state,
               l.updated_at, l.updated_by
          FROM props p
          LEFT JOIN ledger l ON l.prop_id = p.id
         ORDER BY p.name COLLATE NOCASE, p.id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_prop(conn: sqlite3.Connection, prop_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT p.id, p.name, p.initial_state, p.notes,
               COALESCE(l.state, p.initial_state) AS site_state,
               l.updated_at, l.updated_by
          FROM props p LEFT JOIN ledger l ON l.prop_id = p.id
         WHERE p.id = ?
        """,
        (prop_id,),
    ).fetchone()
    if row is None:
        raise DomainError("道具不存在", status=404, code="prop_not_found")
    return dict(row)


def list_shots(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT s.id, s.story_no, s.title, s.notes,
               (SELECT COUNT(*) FROM shot_props sp WHERE sp.shot_id = s.id) AS prop_count,
               (SELECT COUNT(*) FROM shot_changes sc WHERE sc.shot_id = s.id) AS change_count
          FROM shots s
         ORDER BY s.story_no, s.id
        """
    ).fetchall()
    return [dict(r) for r in rows]


def get_shot(conn: sqlite3.Connection, shot_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT id, story_no, title, notes, created_at, updated_at FROM shots WHERE id = ?",
        (shot_id,),
    ).fetchone()
    if row is None:
        raise DomainError("分镜不存在", status=404, code="shot_not_found")
    return dict(row)


def get_shot_script(conn: sqlite3.Connection, shot_id: int) -> dict[str, Any]:
    shot = get_shot(conn, shot_id)
    props = [
        dict(r)
        for r in conn.execute(
            """
            SELECT p.id, p.name, p.initial_state,
                   sc.to_state AS end_change
              FROM shot_props sp
              JOIN props p ON p.id = sp.prop_id
              LEFT JOIN shot_changes sc
                     ON sc.shot_id = sp.shot_id AND sc.prop_id = sp.prop_id
             WHERE sp.shot_id = ?
             ORDER BY p.name COLLATE NOCASE, p.id
            """,
            (shot_id,),
        )
    ]
    shot["props"] = props
    return shot


# 每件道具的相关子查询被 SQLite 用 (prop_id, shot_story_no DESC) 索引
# 定位，ORDER BY ... LIMIT 1 保证至多读取一条较早的镜尾记录。
# 用一个带分隔符的字符串一次取回“变化值 + 来源剧情编号”，
# 避免为同一行再发第二条查询。
_EXPECTED_SQL = """
SELECT sp.prop_id                                   AS prop_id,
       p.name                                       AS prop_name,
       p.initial_state                              AS initial_state,
       COALESCE(l.state, p.initial_state)           AS actual_state,
       sc2.to_state                                 AS end_change,
       (SELECT CAST(prev.shot_story_no AS TEXT) || char(31) || prev.to_state
          FROM shot_changes prev
         WHERE prev.prop_id = sp.prop_id
           AND prev.shot_story_no < :story_no
         ORDER BY prev.shot_story_no DESC
         LIMIT 1)                                   AS prior
  FROM shot_props sp
  JOIN props p  ON p.id = sp.prop_id
  LEFT JOIN ledger l ON l.prop_id = sp.prop_id
  LEFT JOIN shot_changes sc2
         ON sc2.shot_id = sp.shot_id AND sc2.prop_id = sp.prop_id
 WHERE sp.shot_id = :shot_id
 ORDER BY p.name COLLATE NOCASE, p.id
"""


def _parse_prior(raw: str | None) -> tuple[int | None, str | None]:
    if not raw:
        return None, None
    story, state = raw.split(SEP, 1)
    return int(story), state


def expected_for_shot(conn: sqlite3.Connection, shot_id: int) -> dict[str, Any]:
    """计算一镜每件道具的应有状态与现场实况。"""
    shot = get_shot(conn, shot_id)
    rows = conn.execute(
        _EXPECTED_SQL, {"shot_id": shot_id, "story_no": shot["story_no"]}
    ).fetchall()

    props: list[dict[str, Any]] = []
    for r in rows:
        source_story, prior_state = _parse_prior(r["prior"])
        if prior_state is None:
            expected = r["initial_state"]
            source_kind = "initial"
        else:
            expected = prior_state
            source_kind = "change"
        actual = r["actual_state"]
        props.append(
            {
                "prop_id": r["prop_id"],
                "prop_name": r["prop_name"],
                "initial_state": r["initial_state"],
                "expected_state": expected,
                "source_kind": source_kind,
                "source_story_no": source_story,
                "actual_state": actual,
                "matches": actual == expected,
                "end_change": r["end_change"],
            }
        )

    mismatches = [p for p in props if not p["matches"]]
    return {
        "shot": shot,
        "props": props,
        "mismatches": mismatches,
        "matched_count": len(props) - len(mismatches),
        "all_ready": len(mismatches) == 0,
    }


# --------------------------------------------------------------------------
# 剧本维护（永不动 ledger）
# --------------------------------------------------------------------------


def create_prop(
    conn: sqlite3.Connection, name: str, initial_state: str, notes: str = ""
) -> int:
    name = (name or "").strip()
    initial_state = (initial_state or "").strip()
    if not name:
        raise DomainError("道具名称不能为空")
    if not initial_state:
        raise DomainError("初始状态不能为空")
    ts = now_iso()
    with Tx(conn):
        try:
            cur = conn.execute(
                "INSERT INTO props(name, initial_state, notes, created_at) VALUES (?,?,?,?)",
                (name, initial_state, notes.strip(), ts),
            )
        except sqlite3.IntegrityError:
            raise DomainError(f"道具“{name}”已存在")
        prop_id = int(cur.lastrowid)
        # 现场从初始状态起账；此后剧本再改初始值也不回写这里。
        conn.execute(
            "INSERT INTO ledger(prop_id, state, updated_at, updated_by) VALUES (?,?,?,?)",
            (prop_id, initial_state, ts, "init"),
        )
        log_event(conn, "prop_create", f'{{"prop_id":{prop_id}}}')
    return prop_id


def update_prop(
    conn: sqlite3.Connection,
    prop_id: int,
    *,
    name: str | None = None,
    initial_state: str | None = None,
    notes: str | None = None,
) -> None:
    """剧本更正。明确不触碰 ledger。"""
    with Tx(conn):
        current = get_prop(conn, prop_id)
        new_name = current["name"] if name is None else name.strip()
        new_initial = (
            current["initial_state"] if initial_state is None else initial_state.strip()
        )
        new_notes = current["notes"] if notes is None else notes.strip()
        if not new_name:
            raise DomainError("道具名称不能为空")
        if not new_initial:
            raise DomainError("初始状态不能为空")
        if (
            new_name == current["name"]
            and new_initial == current["initial_state"]
            and new_notes == current["notes"]
        ):
            return
        try:
            conn.execute(
                "UPDATE props SET name=?, initial_state=?, notes=? WHERE id=?",
                (new_name, new_initial, new_notes, prop_id),
            )
        except sqlite3.IntegrityError:
            raise DomainError(f"道具“{new_name}”已存在")
        log_event(conn, "prop_update", f'{{"prop_id":{prop_id}}}')


def create_shot(
    conn: sqlite3.Connection,
    *,
    story_no: int,
    title: str = "",
    notes: str = "",
    prop_ids: Iterable[int] | None = None,
    changes: dict[int, str] | None = None,
) -> int:
    story_no = int(story_no)
    ts = now_iso()
    with Tx(conn):
        exists = conn.execute(
            "SELECT 1 FROM shots WHERE story_no = ?", (story_no,)
        ).fetchone()
        if exists:
            raise DomainError(f"剧情编号 {story_no} 已被占用")
        cur = conn.execute(
            "INSERT INTO shots(story_no, title, notes, created_at, updated_at)"
            " VALUES (?,?,?,?,?)",
            (story_no, (title or "").strip(), (notes or "").strip(), ts, ts),
        )
        shot_id = int(cur.lastrowid)
        _write_shot_script(conn, shot_id, story_no, prop_ids, changes, ts)
        log_event(conn, "shot_create", f'{{"shot_id":{shot_id}}}')
    return shot_id


def update_shot_script(
    conn: sqlite3.Connection,
    shot_id: int,
    *,
    story_no: int | None = None,
    title: str | None = None,
    notes: str | None = None,
    prop_ids: Iterable[int] | None = None,
    changes: dict[int, str] | None = None,
) -> dict[str, Any]:
    """更正一镜的剧本。

    只读写这一镜自身的行；跨镜影响面只查询“用到了被改动道具”的分镜。
    返回 impacted_shots 供页面展示，不能触碰 ledger。
    """
    with Tx(conn):
        shot = get_shot(conn, shot_id)
        old_script = get_shot_script(conn, shot_id)
        old_changes = {
            p["id"]: p["end_change"]
            for p in old_script["props"]
            if p["end_change"] is not None
        }
        old_prop_ids = {p["id"] for p in old_script["props"]}

        new_story_no = shot["story_no"] if story_no is None else int(story_no)
        new_title = shot["title"] if title is None else title.strip()
        new_notes = shot["notes"] if notes is None else notes.strip()
        if new_story_no != shot["story_no"]:
            clash = conn.execute(
                "SELECT 1 FROM shots WHERE story_no = ? AND id <> ?",
                (new_story_no, shot_id),
            ).fetchone()
            if clash:
                raise DomainError(f"剧情编号 {new_story_no} 已被占用")

        conn.execute(
            "UPDATE shots SET story_no=?, title=?, notes=?, updated_at=? WHERE id=?",
            (new_story_no, new_title, new_notes, now_iso(), shot_id),
        )

        final_prop_ids = _write_shot_script(
            conn,
            shot_id,
            new_story_no,
            prop_ids if prop_ids is not None else old_prop_ids,
            changes,
            now_iso(),
        )

        # 改动过的道具 = 增/删/改镜尾变化的道具。
        new_changes = {
            int(r["prop_id"]): r["to_state"]
            for r in conn.execute(
                "SELECT prop_id, to_state FROM shot_changes WHERE shot_id=?",
                (shot_id,),
            )
        }
        affected_props = sorted(
            pid
            for pid in set(old_changes) | set(new_changes) | (old_prop_ids ^ final_prop_ids)
            if old_changes.get(pid) != new_changes.get(pid) or pid in (old_prop_ids ^ final_prop_ids)
        )
        # 剧情编号变了，整镜的“之前已有哪条变化”都会变，本镜全部道具都受影响；
        # 位移后落在新旧编号之间的分镜也可能受影响，所以下界取两者较小值。
        moved = new_story_no != shot["story_no"]
        impact_props = (
            sorted(final_prop_ids | old_prop_ids) if moved else affected_props
        )
        lower_bound = min(new_story_no, shot["story_no"]) if moved else new_story_no
        impacted = _impacted_shots_after(conn, impact_props, lower_bound, shot_id)
        if affected_props or new_story_no != shot["story_no"] or new_title != shot["title"] or new_notes != shot["notes"]:
            log_event(
                conn,
                "script_update",
                f'{{"shot_id":{shot_id},"affected_props":{affected_props}}}',
            )
        return {"shot_id": shot_id, "affected_prop_ids": affected_props, "impacted_shots": impacted}


def _write_shot_script(
    conn: sqlite3.Connection,
    shot_id: int,
    story_no: int,
    prop_ids: Iterable[int] | None,
    changes: dict[int, str] | None,
    ts: str,
) -> set[int]:
    current = {
        int(r["prop_id"])
        for r in conn.execute(
            "SELECT prop_id FROM shot_props WHERE shot_id=?", (shot_id,)
        )
    }
    if prop_ids is not None:
        wanted = {int(pid) for pid in prop_ids}
        if wanted:
            marks = ",".join("?" for _ in wanted)
            found = {
                int(r["id"])
                for r in conn.execute(
                    f"SELECT id FROM props WHERE id IN ({marks})", tuple(wanted)
                )
            }
            if found != wanted:
                raise DomainError("包含不存在的道具")
        removed = current - wanted
        added = wanted - current
        if removed:
            marks = ",".join("?" for _ in removed)
            conn.execute(
                f"DELETE FROM shot_props WHERE shot_id=? AND prop_id IN ({marks})",
                (shot_id, *removed),
            )
        for pid in added:
            conn.execute(
                "INSERT INTO shot_props(shot_id, prop_id) VALUES (?,?)", (shot_id, pid)
            )
        current = wanted

    if changes is not None:
        cleaned: dict[int, str] = {}
        for pid, state in changes.items():
            pid = int(pid)
            state = (state or "").strip()
            if not state:
                continue
            if pid not in current:
                raise DomainError("只能给本镜用到的道具登记镜尾变化")
            cleaned[pid] = state
        existing = {
            int(r["prop_id"]): r["to_state"]
            for r in conn.execute(
                "SELECT prop_id, to_state FROM shot_changes WHERE shot_id=?",
                (shot_id,),
            )
        }
        for pid in existing.keys() - cleaned.keys():
            conn.execute(
                "DELETE FROM shot_changes WHERE shot_id=? AND prop_id=?",
                (shot_id, pid),
            )
        for pid, state in cleaned.items():
            if existing.get(pid) == state:
                continue
            conn.execute(
                """
                INSERT INTO shot_changes(shot_id, prop_id, shot_story_no, to_state, updated_at)
                VALUES (?,?,?,?,?)
                ON CONFLICT(shot_id, prop_id) DO UPDATE SET
                    shot_story_no=excluded.shot_story_no,
                    to_state=excluded.to_state,
                    updated_at=excluded.updated_at
                """,
                (shot_id, pid, story_no, state, ts),
            )
    return current


def _impacted_shots_after(
    conn: sqlite3.Connection,
    prop_ids: list[int],
    after_story_no: int,
    exclude_shot_id: int,
) -> list[dict[str, Any]]:
    """只查询用到了被改动道具、且剧情更靠后的分镜。

    先用 idx_shot_props_prop 按道具缩小范围，再按剧情编号过滤；
    不会全表扫描其它分镜。
    """
    if not prop_ids:
        return []
    marks = ",".join("?" for _ in prop_ids)
    rows = conn.execute(
        f"""
        SELECT s.id, s.story_no, s.title,
               group_concat(DISTINCT p.name) AS prop_names
          FROM shot_props sp
          JOIN shots s ON s.id = sp.shot_id
          JOIN props p ON p.id = sp.prop_id
         WHERE sp.prop_id IN ({marks})
           AND s.story_no > ?
           AND s.id <> ?
         GROUP BY s.id, s.story_no, s.title
         ORDER BY s.story_no
        """,
        (*prop_ids, after_story_no, exclude_shot_id),
    ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------
# 现场：复位 / 开拍 / 拍完
# --------------------------------------------------------------------------


def get_active_take(conn: sqlite3.Connection) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT t.*, s.story_no AS current_story_no
          FROM takes t LEFT JOIN shots s ON s.id = t.shot_id
         WHERE t.status = 'active'
         LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    take = dict(row)
    take["changes"] = [
        dict(r)
        for r in conn.execute(
            "SELECT prop_id, prop_name, to_state FROM take_changes"
            " WHERE take_id=? ORDER BY prop_name COLLATE NOCASE",
            (take["id"],),
        )
    ]
    return take


def get_take(conn: sqlite3.Connection, token: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM takes WHERE token=?", (token,)).fetchone()
    if row is None:
        raise DomainError("拍次不存在", status=404, code="take_not_found")
    take = dict(row)
    take["changes"] = [
        dict(r)
        for r in conn.execute(
            "SELECT prop_id, prop_name, to_state FROM take_changes"
            " WHERE take_id=? ORDER BY prop_name COLLATE NOCASE",
            (take["id"],),
        )
    ]
    return take


def register_reset(
    conn: sqlite3.Connection, shot_id: int, prop_id: int, actual_state: str
) -> dict[str, Any]:
    """布置员登记某件道具复位后的实况。

    在拍时暂停复位；复位后无论是否与应有状态一致，现场账都记实况。
    """
    actual_state = (actual_state or "").strip()
    if not actual_state:
        raise DomainError("请填写复位后的实际状态")
    with Tx(conn):
        active = get_active_take(conn)
        if active is not None:
            raise DomainError(
                f"拍次进行中（第 {active['shot_story_no']} 镜），已暂停复位登记",
                status=409,
                code="take_active",
            )
        overview = expected_for_shot(conn, shot_id)
        row = next(
            (p for p in overview["props"] if p["prop_id"] == int(prop_id)), None
        )
        if row is None:
            raise DomainError("该道具不在本镜中", status=404, code="prop_not_in_shot")
        ts = now_iso()
        conn.execute(
            """
            INSERT INTO ledger(prop_id, state, updated_at, updated_by)
            VALUES (?,?,?,?)
            ON CONFLICT(prop_id) DO UPDATE SET
                state=excluded.state,
                updated_at=excluded.updated_at,
                updated_by=excluded.updated_by
            """,
            (prop_id, actual_state, ts, f"reset:shot{shot_id}"),
        )
        conn.execute(
            """
            INSERT INTO resets(shot_id, prop_id, prop_name, expected_state,
                               actual_state, matched, created_at)
            VALUES (?,?,?,?,?,?,?)
            """,
            (
                shot_id,
                prop_id,
                row["prop_name"],
                row["expected_state"],
                actual_state,
                1 if actual_state == row["expected_state"] else 0,
                ts,
            ),
        )
        log_event(conn, "reset", f'{{"shot_id":{shot_id},"prop_id":{prop_id}}}')
        return {
            "prop_id": prop_id,
            "expected_state": row["expected_state"],
            "actual_state": actual_state,
            "matched": actual_state == row["expected_state"],
        }


def start_take(conn: sqlite3.Connection, shot_id: int) -> dict[str, Any]:
    """全部道具就位后登记开拍，并快照该镜的镜尾变化。"""
    with Tx(conn):
        if get_active_take(conn) is not None:
            raise DomainError(
                "已有拍次进行中，一次只能拍一镜", status=409, code="take_active"
            )
        overview = expected_for_shot(conn, shot_id)
        if overview["mismatches"]:
            names = "、".join(p["prop_name"] for p in overview["mismatches"])
            raise DomainError(
                f"还有道具未就位：{names}", status=409, code="props_not_ready"
            )
        ts = now_iso()
        token = secrets.token_urlsafe(18)
        shot = overview["shot"]
        cur = conn.execute(
            """
            INSERT INTO takes(token, shot_id, shot_story_no, shot_title, status, started_at)
            VALUES (?,?,?,?,'active',?)
            """,
            (token, shot_id, shot["story_no"], shot["title"], ts),
        )
        take_id = int(cur.lastrowid)
        changes = [p for p in overview["props"] if p["end_change"] is not None]
        for p in changes:
            conn.execute(
                "INSERT INTO take_changes(take_id, prop_id, prop_name, to_state)"
                " VALUES (?,?,?,?)",
                (take_id, p["prop_id"], p["prop_name"], p["end_change"]),
            )
        log_event(conn, "take_start", f'{{"take_id":{take_id},"shot_id":{shot_id}}}')
        return get_take(conn, token)


def finish_take(conn: sqlite3.Connection, token: str) -> dict[str, Any]:
    """拍完入账：只按开拍快照更新现场账，且每个拍次只入账一次。"""
    with Tx(conn):
        take = get_take(conn, token)
        if take["status"] == "finished":
            # 幂等：不再写 ledger，避免覆盖拍完后发生的新复位。
            conn.execute(
                "UPDATE takes SET finish_duplicate_count = finish_duplicate_count + 1"
                " WHERE id=?",
                (take["id"],),
            )
            log_event(conn, "take_finish_duplicate", f'{{"take_id":{take["id"]}}}')
            duplicate = get_take(conn, token)
            duplicate["duplicate"] = True
            duplicate["applied"] = []
            return duplicate

        ts = now_iso()
        applied = []
        for change in take["changes"]:
            exists = conn.execute(
                "SELECT 1 FROM props WHERE id=?", (change["prop_id"],)
            ).fetchone()
            if exists is None:
                continue
            conn.execute(
                """
                INSERT INTO ledger(prop_id, state, updated_at, updated_by)
                VALUES (?,?,?,?)
                ON CONFLICT(prop_id) DO UPDATE SET
                    state=excluded.state,
                    updated_at=excluded.updated_at,
                    updated_by=excluded.updated_by
                """,
                (change["prop_id"], change["to_state"], ts, f"take:{take['id']}"),
            )
            applied.append(
                {
                    "prop_id": change["prop_id"],
                    "prop_name": change["prop_name"],
                    "to_state": change["to_state"],
                }
            )
        conn.execute(
            "UPDATE takes SET status='finished', finished_at=? WHERE id=?",
            (ts, take["id"]),
        )
        log_event(conn, "take_finish", f'{{"take_id":{take["id"]}}}')
        result = get_take(conn, token)
        result["duplicate"] = False
        result["applied"] = applied
        return result


# --------------------------------------------------------------------------
# 汇总（首页）
# --------------------------------------------------------------------------


def site_state(conn: sqlite3.Connection) -> dict[str, Any]:
    active = get_active_take(conn)
    shots = list_shots(conn)
    summaries = []
    for shot in shots:
        overview = expected_for_shot(conn, shot["id"])
        summaries.append(
            {
                "id": shot["id"],
                "story_no": shot["story_no"],
                "title": shot["title"],
                "prop_count": shot["prop_count"],
                "change_count": shot["change_count"],
                "mismatch_count": len(overview["mismatches"]),
                "all_ready": overview["all_ready"],
            }
        )
    return {
        "props": list_props(conn),
        "shots": summaries,
        "active_take": active,
        "recent_events": [
            dict(r)
            for r in conn.execute(
                "SELECT kind, payload, created_at FROM events"
                " ORDER BY id DESC LIMIT 20"
            )
        ],
    }
