"""SQLite 连接管理与建表脚本。"""
import sqlite3

from flask import current_app, g

SCHEMA = """
PRAGMA foreign_keys = ON;

-- 道具及其剧情初始状态（录入后即为现场起账依据之一）
CREATE TABLE IF NOT EXISTS prop (
    id            INTEGER PRIMARY KEY,
    code          TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    initial_state TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 按剧情编号排列的分镜
CREATE TABLE IF NOT EXISTS shot (
    id       INTEGER PRIMARY KEY,
    seq      INTEGER NOT NULL UNIQUE,
    code     TEXT NOT NULL UNIQUE,
    title    TEXT NOT NULL DEFAULT '',
    synopsis TEXT NOT NULL DEFAULT ''
);

-- 分镜用到的道具，以及该镜的镜尾变化（end_state）。
-- 一行即一条“镜尾状态记录”；无此行代表该镜未用到此道具。
CREATE TABLE IF NOT EXISTS shot_prop (
    shot_id   INTEGER NOT NULL REFERENCES shot(id) ON DELETE CASCADE,
    prop_id   INTEGER NOT NULL REFERENCES prop(id) ON DELETE CASCADE,
    end_state TEXT NOT NULL,
    note      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (shot_id, prop_id)
);

-- 现场道具状态（现场账），随复位登记与拍次入账而变动
CREATE TABLE IF NOT EXISTS site_state (
    prop_id    INTEGER PRIMARY KEY REFERENCES prop(id) ON DELETE CASCADE,
    state      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- 拍次：一次只拍一镜；preparing=布置中, shooting=在拍, done=已拍入账
CREATE TABLE IF NOT EXISTS session (
    id          INTEGER PRIMARY KEY,
    shot_id     INTEGER NOT NULL REFERENCES shot(id),
    status      TEXT NOT NULL CHECK (status IN ('preparing', 'shooting', 'done')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    started_at  TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_session_status ON session(status);

-- 开拍瞬间冻结的镜尾变化，拍完按此入账，与之后的剧本更正隔离
CREATE TABLE IF NOT EXISTS session_snapshot (
    session_id INTEGER NOT NULL REFERENCES session(id) ON DELETE CASCADE,
    prop_id    INTEGER NOT NULL REFERENCES prop(id) ON DELETE CASCADE,
    end_state  TEXT NOT NULL,
    PRIMARY KEY (session_id, prop_id)
);

-- 逐件复位登记；同一拍次同道具仅一条，入账后不可覆盖
CREATE TABLE IF NOT EXISTS reset_report (
    id             INTEGER PRIMARY KEY,
    session_id     INTEGER NOT NULL REFERENCES session(id) ON DELETE CASCADE,
    prop_id        INTEGER NOT NULL REFERENCES prop(id) ON DELETE CASCADE,
    expected_state TEXT NOT NULL,
    reported_state TEXT NOT NULL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (session_id, prop_id)
);

-- 支撑“该镜之前最后一次变化”的按道具反查（LIMIT 1 即停）
CREATE INDEX IF NOT EXISTS idx_shot_prop_prop_shot
    ON shot_prop(prop_id, shot_id);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        conn = sqlite3.connect(
            current_app.config["DATABASE"],
            detect_types=sqlite3.PARSE_DECLTYPES,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()
