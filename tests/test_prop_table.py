"""道具复位台的规则级测试。"""

from __future__ import annotations

import re
import sqlite3

import pytest

from app import create_app, domain
from app.db import get_db


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "test.sqlite3"),
            "SECRET_KEY": "test",
        }
    )
    yield app


@pytest.fixture()
def ctx(app):
    with app.app_context() as c:
        yield c


@pytest.fixture()
def conn(ctx):
    return get_db()


@pytest.fixture()
def client(app):
    return app.test_client()


def seed_basic(conn):
    """钥匙：A→B→C 三镜；灯笼：只在第 2 镜。"""
    key = domain.create_prop(conn, "铜钥匙", "挂在门边")
    lamp = domain.create_prop(conn, "灯笼", "熄灭")
    s1 = domain.create_shot(
        conn,
        story_no=1,
        title="雨夜进门",
        prop_ids=[key],
        changes={key: "插在锁上"},
    )
    s2 = domain.create_shot(
        conn,
        story_no=2,
        title="进屋",
        prop_ids=[key, lamp],
        changes={key: "放在桌上", lamp: "点亮"},
    )
    s3 = domain.create_shot(conn, story_no=3, title="读信", prop_ids=[key])
    return {"key": key, "lamp": lamp, "s1": s1, "s2": s2, "s3": s3}


# --------------------------------------------------------------------------
# 账目起点与剧本/现场分离
# --------------------------------------------------------------------------


def test_ledger_starts_from_initial_state(conn):
    pid = domain.create_prop(conn, "怀表", "停在三点")
    prop = domain.get_prop(conn, pid)
    assert prop["site_state"] == "停在三点"
    assert prop["updated_by"] == "init"


def test_script_initial_edit_does_not_touch_ledger(conn):
    pid = domain.create_prop(conn, "怀表", "停在三点")
    domain.update_prop(conn, pid, initial_state="停在四点")
    prop = domain.get_prop(conn, pid)
    assert prop["initial_state"] == "停在四点"
    assert prop["site_state"] == "停在三点"  # 现场账不被剧本更正回写


def test_expected_uses_latest_earlier_change_only(conn):
    ids = seed_basic(conn)
    # 第 3 镜之前：第 2 镜把钥匙变成“放在桌上”，应取它而不是第 1 镜。
    overview = domain.expected_for_shot(conn, ids["s3"])
    key_row = next(p for p in overview["props"] if p["prop_id"] == ids["key"])
    assert key_row["expected_state"] == "放在桌上"
    assert key_row["source_kind"] == "change"
    assert key_row["source_story_no"] == 2


def test_expected_falls_back_to_initial_before_any_change(conn):
    ids = seed_basic(conn)
    overview = domain.expected_for_shot(conn, ids["s2"])
    key_row = next(p for p in overview["props"] if p["prop_id"] == ids["key"])
    lamp_row = next(p for p in overview["props"] if p["prop_id"] == ids["lamp"])
    assert key_row["expected_state"] == "插在锁上"  # 第 1 镜的镜尾
    assert lamp_row["expected_state"] == "熄灭"      # 无更早变化 → 初始
    assert lamp_row["source_kind"] == "initial"


def test_later_change_never_leaks_backwards(conn):
    ids = seed_basic(conn)
    overview = domain.expected_for_shot(conn, ids["s2"])
    key_row = next(p for p in overview["props"] if p["prop_id"] == ids["key"])
    assert key_row["expected_state"] != "放在桌上"


def test_site_mismatch_list_only_shows_unready(conn):
    ids = seed_basic(conn)
    # 现场钥匙还在门边；第 2 镜应有“插在锁上”，灯笼初始熄灭与应有熄灭一致。
    overview = domain.expected_for_shot(conn, ids["s2"])
    names = [p["prop_name"] for p in overview["mismatches"]]
    assert names == ["铜钥匙"]
    assert overview["matched_count"] == 1
    assert overview["all_ready"] is False


# --------------------------------------------------------------------------
# 复位
# --------------------------------------------------------------------------


def test_reset_writes_actual_state_and_can_still_mismatch(conn):
    ids = seed_basic(conn)
    result = domain.register_reset(conn, ids["s2"], ids["key"], "挂在门边")
    assert result["matched"] is False
    assert domain.get_prop(conn, ids["key"])["site_state"] == "挂在门边"
    result = domain.register_reset(conn, ids["s2"], ids["key"], "插在锁上")
    assert result["matched"] is True
    overview = domain.expected_for_shot(conn, ids["s2"])
    assert overview["all_ready"] is True


def test_reset_rejects_prop_not_in_shot(conn):
    ids = seed_basic(conn)
    with pytest.raises(domain.DomainError) as ei:
        domain.register_reset(conn, ids["s3"], ids["lamp"], "点亮")
    assert ei.value.code == "prop_not_in_shot"


# --------------------------------------------------------------------------
# 开拍 / 拍完 / 重报
# --------------------------------------------------------------------------


def test_start_requires_all_ready(conn):
    ids = seed_basic(conn)
    with pytest.raises(domain.DomainError) as ei:
        domain.start_take(conn, ids["s2"])
    assert ei.value.code == "props_not_ready"


def test_only_one_active_take_and_reset_paused(conn):
    ids = seed_basic(conn)
    domain.register_reset(conn, ids["s1"], ids["key"], "挂在门边")
    take = domain.start_take(conn, ids["s1"])
    assert take["status"] == "active"

    with pytest.raises(domain.DomainError) as ei:
        domain.start_take(conn, ids["s3"])
    assert ei.value.code == "take_active"

    with pytest.raises(domain.DomainError) as ei:
        domain.register_reset(conn, ids["s1"], ids["key"], "插在锁上")
    assert ei.value.code == "take_active"

    # 拍完后复位才恢复
    domain.finish_take(conn, take["token"])
    domain.register_reset(conn, ids["s3"], ids["key"], "挂在门边")


def test_finish_applies_snapshot_not_later_script_edit(conn):
    ids = seed_basic(conn)
    domain.register_reset(conn, ids["s1"], ids["key"], "挂在门边")
    take = domain.start_take(conn, ids["s1"])
    # 开拍后改稿：第 1 镜镜尾改成“掉在地上”
    domain.update_shot_script(conn, ids["s1"], changes={ids["key"]: "掉在地上"})
    assert domain.get_prop(conn, ids["key"])["site_state"] == "挂在门边"
    detail = domain.finish_take(conn, take["token"])
    assert detail["applied"] == [
        {"prop_id": ids["key"], "prop_name": "铜钥匙", "to_state": "插在锁上"}
    ]
    assert domain.get_prop(conn, ids["key"])["site_state"] == "插在锁上"


def test_duplicate_finish_does_not_overwrite_later_reset(conn):
    ids = seed_basic(conn)
    domain.register_reset(conn, ids["s1"], ids["key"], "挂在门边")
    take = domain.start_take(conn, ids["s1"])
    domain.finish_take(conn, take["token"])
    assert domain.get_prop(conn, ids["key"])["site_state"] == "插在锁上"

    # 拍完后场务为下一镜做了复位
    domain.register_reset(conn, ids["s2"], ids["key"], "插在锁上")
    domain.register_reset(conn, ids["s2"], ids["lamp"], "熄灭")
    # 现场此刻为“桌上”才对；先手动设成桌上以便区分
    domain.register_reset(conn, ids["s2"], ids["key"], "放在桌上")
    before = domain.get_prop(conn, ids["key"])["site_state"]
    assert before == "放在桌上"

    again = domain.finish_take(conn, take["token"])
    assert again["duplicate"] is True
    assert again["applied"] == []
    assert domain.get_prop(conn, ids["key"])["site_state"] == "放在桌上"
    stored = domain.get_take(conn, take["token"])
    assert stored["finish_duplicate_count"] == 1


def test_next_shot_uses_new_ledger(conn):
    ids = seed_basic(conn)
    domain.register_reset(conn, ids["s1"], ids["key"], "挂在门边")
    take = domain.start_take(conn, ids["s1"])
    domain.finish_take(conn, take["token"])
    # 第 2 镜应有：钥匙 = 插在锁上（第 1 镜尾），灯 = 熄灭（初始）
    overview = domain.expected_for_shot(conn, ids["s2"])
    assert overview["all_ready"] is True
    take2 = domain.start_take(conn, ids["s2"])
    domain.finish_take(conn, take2["token"])
    assert domain.get_prop(conn, ids["key"])["site_state"] == "放在桌上"
    assert domain.get_prop(conn, ids["lamp"])["site_state"] == "点亮"
    # 第 3 镜现场应正好接上第 2 镜尾
    overview3 = domain.expected_for_shot(conn, ids["s3"])
    assert overview3["all_ready"] is True


# --------------------------------------------------------------------------
# 剧本更正
# --------------------------------------------------------------------------


def test_script_edit_never_changes_site_state(conn):
    ids = seed_basic(conn)
    before = {p["id"]: p["site_state"] for p in domain.list_props(conn)}
    domain.update_shot_script(
        conn, ids["s2"], changes={ids["key"]: "被带走", ids["lamp"]: "熄灭"}
    )
    domain.update_prop(conn, ids["lamp"], initial_state="点亮")
    after = {p["id"]: p["site_state"] for p in domain.list_props(conn)}
    assert before == after


def test_impact_scope_only_touches_related_shots(conn):
    ids = seed_basic(conn)
    # 只把第 2 镜的灯笼改成新值（钥匙的镜尾保持原样）；第 3 镜只用钥匙，不该受影响。
    result = domain.update_shot_script(
        conn, ids["s2"], changes={ids["key"]: "放在桌上", ids["lamp"]: "点着"}
    )
    impacted = [s["id"] for s in result["impacted_shots"]]
    assert ids["s3"] not in impacted
    assert result["affected_prop_ids"] == [ids["lamp"]]

    # 钥匙改了，后续第 3 镜就要重新核对。
    result = domain.update_shot_script(
        conn, ids["s2"], changes={ids["key"]: "揣进兜里", ids["lamp"]: "点着"}
    )
    impacted = [s["id"] for s in result["impacted_shots"]]
    assert impacted == [ids["s3"]]


def test_story_no_change_moves_change_records_and_expected(conn):
    ids = seed_basic(conn)
    # 把第 1 镜挪到第 10 镜后，第 2 镜之前不再有第 1 镜的变化。
    domain.update_shot_script(conn, ids["s1"], story_no=10)
    overview = domain.expected_for_shot(conn, ids["s2"])
    key_row = next(p for p in overview["props"] if p["prop_id"] == ids["key"])
    assert key_row["source_kind"] == "initial"
    # 触发器保证反规范化的剧情编号跟着走。
    row = conn.execute(
        "SELECT shot_story_no FROM shot_changes WHERE shot_id=?", (ids["s1"],)
    ).fetchone()
    assert row["shot_story_no"] == 10


def test_duplicate_story_no_rejected(conn):
    ids = seed_basic(conn)
    with pytest.raises(domain.DomainError):
        domain.update_shot_script(conn, ids["s2"], story_no=1)
    with pytest.raises(domain.DomainError):
        domain.create_shot(conn, story_no=1)


# --------------------------------------------------------------------------
# “每件道具至多读取一条较早记录”的证据
# --------------------------------------------------------------------------


def test_prior_lookup_uses_index_and_single_row(conn):
    ids = seed_basic(conn)
    plan = conn.execute(
        "EXPLAIN QUERY PLAN " + domain._EXPECTED_SQL,
        {"shot_id": ids["s3"], "story_no": 3},
    ).fetchall()
    text = "\n".join(r["detail"] for r in plan)
    assert "idx_shot_changes_lookup" in text
    assert "prop_id=?" in text.replace(" ", "")
    assert "shot_story_no<?" in text.replace(" ", "")


def test_query_returns_one_prior_row_per_prop_even_with_many_changes(conn):
    # 为同一件道具铺 50 条更早变化，验证仍然只取最后一条。
    pid = domain.create_prop(conn, "长链", "v0")
    last_shot = None
    for i in range(1, 51):
        s = domain.create_shot(
            conn, story_no=i, title=f"镜{i}", prop_ids=[pid], changes={pid: f"v{i}"}
        )
        last_shot = s
    target = domain.create_shot(conn, story_no=51, prop_ids=[pid])
    overview = domain.expected_for_shot(conn, target)
    row = overview["props"][0]
    assert row["expected_state"] == "v50"
    assert row["source_kind"] == "change"


# --------------------------------------------------------------------------
# 页面路由冒烟
# --------------------------------------------------------------------------


def test_pages_render_and_flow(client, conn):
    ids = seed_basic(conn)
    assert client.get("/").status_code == 200
    assert client.get("/props").status_code == 200
    detail = client.get(f"/shots/{ids['s2']}")
    body = detail.get_data(as_text=True)
    assert detail.status_code == 200
    # 页面只列未就位的道具：钥匙在表内，已就位的灯笼不出现
    assert "登记复位" in body
    assert "铜钥匙" in body
    assert "灯笼" not in body

    # 未就位时开拍被拒
    resp = client.post(f"/shots/{ids['s2']}/start", follow_redirects=True)
    assert "还有道具未就位" in resp.get_data(as_text=True)

    # 页面登记复位后开拍
    client.post(
        f"/shots/{ids['s2']}/reset",
        data={"prop_id": ids["key"], "actual_state": "插在锁上"},
        follow_redirects=True,
    )
    resp = client.post(f"/shots/{ids['s2']}/start")
    assert resp.status_code == 302
    take_url = resp.headers["Location"]
    take_page = client.get(take_url)
    assert take_page.status_code == 200
    token = re.search(r"/takes/([^/]+)", take_url).group(1)

    # 在拍时复位页面按钮禁用，直连 POST 也被拒
    live = client.get(f"/shots/{ids['s2']}").get_data(as_text=True)
    assert "复位登记已暂停" in live
    blocked = client.post(
        f"/shots/{ids['s2']}/reset",
        data={"prop_id": ids["key"], "actual_state": "乱放"},
    )
    assert blocked.status_code == 409

    # 拍完入账
    client.post(f"/takes/{token}/finish", follow_redirects=True)
    assert domain.get_prop(conn, ids["key"])["site_state"] == "放在桌上"

    # 重报不覆盖拍完后的复位
    client.post(
        f"/shots/{ids['s2']}/reset",
        data={"prop_id": ids["key"], "actual_state": "插在锁上"},
        follow_redirects=True,
    )
    resp = client.post(f"/takes/{token}/finish", follow_redirects=True)
    assert "早已入账" in resp.get_data(as_text=True)
    assert domain.get_prop(conn, ids["key"])["site_state"] == "插在锁上"


def test_edit_shot_page_reflects_script(client, conn):
    ids = seed_basic(conn)
    page = client.get(f"/shots/{ids['s2']}/edit").get_data(as_text=True)
    assert "放在桌上" in page
    assert "点亮" in page
    resp = client.post(
        f"/shots/{ids['s2']}/edit",
        data={
            "story_no": "2",
            "title": "进屋",
            "notes": "",
            "prop_ids": [str(ids["key"])],
            "end_change_" + str(ids["key"]): "放在桌上",
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    # 灯笼被移出本镜，其镜尾变化应被级联清掉
    leftover = conn.execute(
        "SELECT COUNT(*) c FROM shot_changes WHERE shot_id=?", (ids["s2"],)
    ).fetchone()["c"]
    assert leftover == 1


def test_api_expected_json(client, conn):
    ids = seed_basic(conn)
    data = client.get(f"/api/shots/{ids['s2']}/expected").get_json()
    assert data["all_ready"] is False
    assert data["shot"]["story_no"] == 2
    assert len(data["mismatches"]) == 1


def test_story_no_move_later_flags_between_shots(conn):
    # 1、2、3 三镜都用同一道具；把第 1 镜挪到第 4 镜，原来第 2/3 镜
    # （现在变成 2/3 且在旧位置之后）的应有状态都会变，应被标出。
    pid = domain.create_prop(conn, "信", "封着")
    s1 = domain.create_shot(conn, story_no=1, prop_ids=[pid], changes={pid: "拆开"})
    s2 = domain.create_shot(conn, story_no=2, prop_ids=[pid])
    s3 = domain.create_shot(conn, story_no=3, prop_ids=[pid])
    result = domain.update_shot_script(conn, s1, story_no=4)
    impacted = [s["id"] for s in result["impacted_shots"]]
    assert s1 not in impacted
    assert set(impacted) == {s2, s3}


def test_story_move_flags_props_removed_from_shot(conn):
    # 第 1 镜原本用钥匙并留下镜尾；挪到后面同时把钥匙移出本镜，
    # 第 2 镜的钥匙应有状态会退回初始，也应被标为受影响。
    key = domain.create_prop(conn, "钥匙2", "门边")
    s1 = domain.create_shot(conn, story_no=1, prop_ids=[key], changes={key: "锁上"})
    s2 = domain.create_shot(conn, story_no=2, prop_ids=[key])
    result = domain.update_shot_script(conn, s1, story_no=5, prop_ids=[])
    impacted = [s["id"] for s in result["impacted_shots"]]
    assert impacted == [s2]
