"""演示数据：三个道具、四个分镜，含跨镜变化，便于试跳拍。"""
from __future__ import annotations

import sqlite3


def seed_demo(conn: sqlite3.Connection) -> None:
    props = {
        "P01": ("旧怀表", "合上，指针停在 09:15"),
        "P02": ("情书",   "折好，装在风衣内袋"),
        "P03": ("茶杯",   "空杯，放在书桌左侧"),
    }
    prop_ids: dict[str, int] = {}
    for code, (name, initial) in props.items():
        row = conn.execute("SELECT id FROM prop WHERE code = ?", (code,)).fetchone()
        if row:
            prop_ids[code] = row["id"]
            continue
        cur = conn.execute(
            "INSERT INTO prop (code, name, initial_state) VALUES (?, ?, ?)",
            (code, name, initial),
        )
        prop_ids[code] = cur.lastrowid
        conn.execute(
            "INSERT INTO site_state (prop_id, state) VALUES (?, ?)",
            (cur.lastrowid, initial),
        )

    # (序号, 镜号, 标题, 简介)
    shots = [
        (1, "S01", "书房初见", "男主在书房发现怀表与情书。"),
        (2, "S02", "争吵",     "争执中茶杯被打翻、情书被摊开。"),
        (3, "S03", "读信",     "男主坐下读摊开的信，怀表打开。"),
        (4, "S04", "离别",     "男主合上怀表带走，情书折回内袋。"),
    ]
    shot_ids: dict[str, int] = {}
    for seq, code, title, synopsis in shots:
        row = conn.execute("SELECT id FROM shot WHERE code = ?", (code,)).fetchone()
        if row:
            shot_ids[code] = row["id"]
            continue
        cur = conn.execute(
            "INSERT INTO shot (seq, code, title, synopsis) VALUES (?, ?, ?, ?)",
            (seq, code, title, synopsis),
        )
        shot_ids[code] = cur.lastrowid

    # 每镜用到的道具及镜尾变化
    usage = {
        "S01": [
            ("P01", "打开，平放在书桌中央", "男主打开怀表"),
            ("P03", "空杯，放在书桌右侧",   "杯子被挪到右侧"),
        ],
        "S02": [
            ("P02", "摊开，掉在地上",       "情书被甩出摊开"),
            ("P03", "翻倒，茶水淌在书桌",   "茶杯打翻"),
        ],
        "S03": [
            ("P01", "打开，握在男主手中",   "拿起怀表"),
            ("P02", "摊开，捧在男主手中",   "捡起信读"),
        ],
        "S04": [
            ("P01", "合上，装进风衣口袋",   "带走怀表"),
            ("P02", "折好，装回风衣内袋",   "情书收回"),
        ],
    }
    for shot_code, items in usage.items():
        for prop_code, end_state, note in items:
            conn.execute(
                "INSERT OR IGNORE INTO shot_prop "
                "(shot_id, prop_id, end_state, note) VALUES (?, ?, ?, ?)",
                (shot_ids[shot_code], prop_ids[prop_code], end_state, note),
            )
    conn.commit()
