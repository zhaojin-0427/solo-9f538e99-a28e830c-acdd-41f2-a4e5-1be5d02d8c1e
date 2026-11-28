-- 道具复位台数据模型
-- 剧本(shots/shot_props/shot_changes) 与 现场账(ledger) 严格分离：
--   剧本更正永远不改 ledger；只有现场复位和拍次入账会改 ledger。

CREATE TABLE IF NOT EXISTS props (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    initial_state TEXT NOT NULL,
    notes         TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);

-- 现场账：每件道具当前在片场的真实状态。
CREATE TABLE IF NOT EXISTS ledger (
    prop_id    INTEGER PRIMARY KEY REFERENCES props(id) ON DELETE CASCADE,
    state      TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'init'
);

CREATE TABLE IF NOT EXISTS shots (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    story_no   INTEGER NOT NULL UNIQUE,   -- 剧情编号，决定剧情先后
    title      TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shot_props (
    shot_id INTEGER NOT NULL REFERENCES shots(id) ON DELETE CASCADE,
    prop_id INTEGER NOT NULL REFERENCES props(id) ON DELETE CASCADE,
    PRIMARY KEY (shot_id, prop_id)
);

CREATE INDEX IF NOT EXISTS idx_shot_props_prop
    ON shot_props(prop_id, shot_id);

-- 镜尾变化：只记录“这一镜结束时确实变了的道具”。
-- shot_story_no 是 shots.story_no 的反规范化副本，专为
-- “每件道具至多读一条更早的镜尾记录”的单行查找服务。
CREATE TABLE IF NOT EXISTS shot_changes (
    shot_id        INTEGER NOT NULL,
    prop_id        INTEGER NOT NULL,
    shot_story_no  INTEGER NOT NULL,
    to_state       TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    PRIMARY KEY (shot_id, prop_id),
    FOREIGN KEY (shot_id, prop_id)
        REFERENCES shot_props(shot_id, prop_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_shot_changes_lookup
    ON shot_changes(prop_id, shot_story_no DESC);

CREATE INDEX IF NOT EXISTS idx_shot_changes_story
    ON shot_changes(shot_story_no, prop_id);

-- 剧情编号被更正时，只同步这一镜自己的变化行（不触碰别的镜）。
CREATE TRIGGER IF NOT EXISTS trg_shot_story_no_sync
AFTER UPDATE OF story_no ON shots
FOR EACH ROW
BEGIN
    UPDATE shot_changes
       SET shot_story_no = NEW.story_no
     WHERE shot_id = NEW.id;
END;

-- 拍次：开拍时把当时的镜尾变化快照进 take_changes。
-- 一次只允许一个 active 拍次，由部分唯一索引在数据库层兜底。
CREATE TABLE IF NOT EXISTS takes (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    token                  TEXT NOT NULL UNIQUE,
    shot_id                INTEGER REFERENCES shots(id) ON DELETE SET NULL,
    shot_story_no          INTEGER NOT NULL,
    shot_title             TEXT NOT NULL DEFAULT '',
    status                 TEXT NOT NULL CHECK (status IN ('active', 'finished')),
    started_at             TEXT NOT NULL,
    finished_at            TEXT,
    finish_duplicate_count INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_takes_single_active
    ON takes(status) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS take_changes (
    take_id   INTEGER NOT NULL REFERENCES takes(id) ON DELETE CASCADE,
    prop_id   INTEGER NOT NULL REFERENCES props(id),
    prop_name TEXT NOT NULL,
    to_state  TEXT NOT NULL,
    PRIMARY KEY (take_id, prop_id)
);

-- 复位登记流水：保留判定时的应有状态，便于核对。
CREATE TABLE IF NOT EXISTS resets (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    shot_id        INTEGER REFERENCES shots(id) ON DELETE SET NULL,
    prop_id        INTEGER NOT NULL REFERENCES props(id),
    prop_name      TEXT NOT NULL,
    expected_state TEXT NOT NULL,
    actual_state   TEXT NOT NULL,
    matched        INTEGER NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_resets_shot ON resets(shot_id, created_at);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind, id);
