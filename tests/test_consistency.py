"""一致性、并发与“只访问相关分镜”的额外核对。"""

from __future__ import annotations

import os
import sqlite3
import threading

import pytest

from app import create_app, domain
from app.db import connect, get_db


@pytest.fixture()
def app(tmp_path):
    return create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "test.sqlite3"),
            "SECRET_KEY": "test",
        }
    )


@pytest.fixture()
def client(app):
    return app.test_client()


def seed(conn):
    key = domain.create_prop(conn, "钥匙", "门边")
    lamp = domain.create_prop(conn, "灯笼", "灭")
    s1 = domain.create_shot(conn, story_no=1, prop_ids=[key], changes={key: "锁上"})
    s2 = domain.create_shot(
        conn, story_no=2, prop_ids=[key, lamp], changes={key: "桌上", lamp: "亮"}
    )
    s3 = domain.create_shot(conn, story_no=3, prop_ids=[key])
    return key, lamp, s1, s2, s3


def test_state_survives_restart(tmp_path):
    db_path = str(tmp_path / "persist.sqlite3")
    a = create_app({"TESTING": True, "DATABASE": db_path})
    with a.app_context():
        c = get_db()
        key, lamp, s1, s2, s3 = seed(c)
        domain.register_reset(c, s1, key, "门边")
        t = domain.start_take(c, s1)
        domain.finish_take(c, t["token"])

    b = create_app({"TESTING": True, "DATABASE": db_path})
    with b.app_context():
        c = get_db()
        assert domain.get_prop(c, key)["site_state"] == "锁上"
        take = domain.get_take(c, t["token"])
        assert take["status"] == "finished"
        # 重启后一拍次仍可安全重报
        again = domain.finish_take(c, t["token"])
        assert again["duplicate"] is True
        assert domain.get_prop(c, key)["site_state"] == "锁上"


def test_db_rejects_second_active_take(tmp_path):
    """绕过 domain 直接插两条 active，数据库层必须拒绝。"""
    a = create_app({"TESTING": True, "DATABASE": str(tmp_path / "acts.sqlite3")})
    with a.app_context():
        c = get_db()
        c.execute(
            "INSERT INTO takes(token, shot_story_no, status, started_at)"
            " VALUES ('a', 1, 'active', 'x')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO takes(token, shot_story_no, status, started_at)"
                " VALUES ('b', 2, 'active', 'x')"
            )


def test_concurrent_start_only_one_wins(tmp_path):
    db_path = str(tmp_path / "race.sqlite3")
    a = create_app({"TESTING": True, "DATABASE": db_path})
    with a.app_context():
        seed(get_db())

    results: list[str] = []
    barrier = threading.Barrier(3)

    def worker():
        conn = connect(db_path)
        barrier.wait()
        try:
            domain.start_take(conn, 1)
            results.append("ok")
        except domain.DomainError as e:
            results.append(e.code)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count("ok") == 1
    assert results.count("take_active") == 2


def test_concurrent_finish_applies_once(tmp_path):
    db_path = str(tmp_path / "race2.sqlite3")
    a = create_app({"TESTING": True, "DATABASE": db_path})
    with a.app_context():
        c = get_db()
        key, lamp, s1, s2, s3 = seed(c)
        domain.register_reset(c, s1, key, "门边")
        token = domain.start_take(c, s1)["token"]

    applied: list[bool] = []
    barrier = threading.Barrier(4)

    def worker():
        conn = connect(db_path)
        barrier.wait()
        try:
            r = domain.finish_take(conn, token)
            applied.append(bool(r["applied"]))
        finally:
            conn.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert applied.count(True) == 1
    with a.app_context():
        assert domain.get_prop(get_db(), key)["site_state"] == "锁上"


def test_impact_query_only_scans_related_props(tmp_path):
    a = create_app({"TESTING": True, "DATABASE": str(tmp_path / "plan.sqlite3")})
    with a.app_context():
        c = get_db()
        key, lamp, s1, s2, s3 = seed(c)
        plan = c.execute(
            "EXPLAIN QUERY PLAN "
            "SELECT s.id FROM shot_props sp JOIN shots s ON s.id=sp.shot_id "
            "WHERE sp.prop_id IN (?) AND s.story_no > ?",
            (lamp, 2),
        ).fetchall()
        text = " ".join(r["detail"] for r in plan)
        assert "idx_shot_props_prop" in text


def test_expected_plan_single_prior_lookup(tmp_path):
    a = create_app({"TESTING": True, "DATABASE": str(tmp_path / "plan2.sqlite3")})
    with a.app_context():
        c = get_db()
        key, lamp, s1, s2, s3 = seed(c)
        plan = c.execute(
            "EXPLAIN QUERY PLAN " + domain._EXPECTED_SQL,
            {"shot_id": s3, "story_no": 3},
        ).fetchall()
        details = [r["detail"] for r in plan]
        prior_lines = [d for d in details if "shot_changes" in d]
        # 子查询只有一处，且用到了 (prop_id, shot_story_no) 的查找索引
        assert any("idx_shot_changes_lookup" in d for d in prior_lines)
        assert all("SCAN" not in d for d in prior_lines), prior_lines
