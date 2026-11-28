"""场景一：试跳拍——不按剧情顺序选镜，验证应有状态推算与整条复位/开拍/入账流程。"""
from conftest import flash_texts, prop_id_by_code, shot_id_by_code, site_state


def _expected(conn, shot_code):
    """按服务层同样的规则取某镜每件道具的应有状态（prop_id -> state）。"""
    return {r["prop_id"]: r["expected_state"] for r in conn.execute(
        """
        SELECT sp.prop_id,
               COALESCE((SELECT sp2.end_state FROM shot_prop sp2
                          WHERE sp2.prop_id = sp.prop_id AND sp2.shot_id < sp.shot_id
                          ORDER BY sp2.shot_id DESC LIMIT 1),
                        p.initial_state) AS expected_state
          FROM shot_prop sp JOIN prop p ON p.id = sp.prop_id
          JOIN shot s ON s.id = sp.shot_id
         WHERE s.code = ?
        """, (shot_code,)).fetchall()}


def test_earliest_shot_uses_initial_states(client, ctx):
    """第一镜之前没有任何变化，应有状态全部回落为初始状态。"""
    s01 = shot_id_by_code(ctx, "S01")
    client.post(f"/sessions/open/{s01}", follow_redirects=True)
    expected = _expected(ctx, "S01")
    p01 = prop_id_by_code(ctx, "P01")
    p03 = prop_id_by_code(ctx, "P03")
    assert expected[p01] == "合上，指针停在 09:15"
    assert expected[p03] == "空杯，放在书桌左侧"


def test_start_gate_blocks_until_all_in_place(client, ctx):
    """开拍门槛：只要还有一件不符就不能开拍；全部就位后放行。"""
    s01 = shot_id_by_code(ctx, "S01")
    client.post(f"/sessions/open/{s01}", follow_redirects=True)
    sid = ctx.execute("SELECT id FROM session WHERE status='preparing'").fetchone()["id"]
    # 初始即一致，本可直接开拍；人为把 P01 现场碰乱，制造真实不符
    p01 = prop_id_by_code(ctx, "P01")
    ctx.execute("UPDATE site_state SET state='被人动过' WHERE prop_id=?", (p01,))
    ctx.commit()
    resp = client.post(f"/sessions/{sid}/start", follow_redirects=True)
    assert "还有道具未就位" in flash_texts(resp)
    assert ctx.execute("SELECT status FROM session WHERE id=?", (sid,)).fetchone()["status"] == "preparing"
    # 复位到应有状态后放行
    client.post(f"/sessions/{sid}/reset",
                data={"prop_id": p01, "reported_state": _expected(ctx, "S01")[p01]},
                follow_redirects=True)
    client.post(f"/sessions/{sid}/start", follow_redirects=True)
    assert ctx.execute("SELECT status FROM session WHERE id=?", (sid,)).fetchone()["status"] == "shooting"


def test_jump_shoot_s02_then_s04_uses_last_earlier_change(client, ctx):
    """跳拍：先拍剧情第 2 镜，再跳拍第 4 镜。

    S02 应有状态：P02 取初始（S02 之前无 P02 记录）、P03 取 S01 镜尾。
    S04 应有状态：P01 取 S03 之前最近的 S01 记录；P02 取 S03 之前最近的 S02 记录。
    应有状态只看剧本中该镜之前的镜尾记录，与实际拍摄先后无关。
    """
    # ---- 第一个拍次：S02 ----
    # P02 在 S02 之前无镜尾记录 -> 应有状态=其初始状态，现场本就一致；
    # P03 的应有状态取 S01 镜尾“放右侧”，现场还是初始“放左侧” -> 仅 1 件不符。
    s02 = shot_id_by_code(ctx, "S02")
    resp = client.post(f"/sessions/open/{s02}", follow_redirects=True)
    text = flash_texts(resp)
    assert "还有 1 件道具未就位" in text

    p02 = prop_id_by_code(ctx, "P02")
    p03 = prop_id_by_code(ctx, "P03")
    sid = ctx.execute("SELECT id FROM session WHERE status='preparing'").fetchone()["id"]
    exp_s02 = _expected(ctx, "S02")
    assert exp_s02[p02] == "折好，装在风衣内袋"  # 初始状态
    assert exp_s02[p03] == "空杯，放在书桌右侧"   # S01 镜尾

    # 未全部就位时开拍被拒
    resp = client.post(f"/sessions/{sid}/start", follow_redirects=True)
    assert "还有道具未就位" in flash_texts(resp)

    # 对本就一致的 P02 强行登记复位会被拒（网页也不会给它登记表单）
    resp = client.post(f"/sessions/{sid}/reset",
                       data={"prop_id": p02, "reported_state": exp_s02[p02]},
                       follow_redirects=True)
    assert "无需复位登记" in flash_texts(resp)
    assert site_state(ctx, "P02") == exp_s02[p02]

    # 复位唯一不符的 P03；同拍次同道具再报不能覆盖
    client.post(f"/sessions/{sid}/reset",
                data={"prop_id": p03, "reported_state": exp_s02[p03]},
                follow_redirects=True)
    assert site_state(ctx, "P03") == exp_s02[p03]
    resp = client.post(f"/sessions/{sid}/reset",
                       data={"prop_id": p03, "reported_state": "恶意覆盖状态"},
                       follow_redirects=True)
    assert "已登记过复位" in flash_texts(resp)
    assert site_state(ctx, "P03") == exp_s02[p03]
    resp = client.post(f"/sessions/{sid}/reset",
                       data={"prop_id": p03, "reported_state": exp_s02[p03]},
                       follow_redirects=True)
    assert "已登记过复位" in flash_texts(resp)

    # 就位 -> 开拍（复位暂停）-> 拍完入账
    client.post(f"/sessions/{sid}/start", follow_redirects=True)
    assert ctx.execute("SELECT status FROM session WHERE id=?", (sid,)).fetchone()["status"] == "shooting"
    resp = client.post(f"/sessions/{sid}/reset",
                       data={"prop_id": p03, "reported_state": "在拍中试图改"},
                       follow_redirects=True)
    assert "暂停复位登记" in flash_texts(resp)
    assert site_state(ctx, "P03") == exp_s02[p03]

    client.post(f"/sessions/{sid}/finish", follow_redirects=True)
    assert ctx.execute("SELECT status FROM session WHERE id=?", (sid,)).fetchone()["status"] == "done"
    # 按 S02 镜尾变化入账
    assert site_state(ctx, "P02") == "摊开，掉在地上"
    assert site_state(ctx, "P03") == "翻倒，茶水淌在书桌"
    # 未用到的 P01 不受影响
    assert site_state(ctx, "P01") == "合上，指针停在 09:15"

    # ---- 第二个拍次：跳拍 S04 ----
    s04 = shot_id_by_code(ctx, "S04")
    client.post(f"/sessions/open/{s04}", follow_redirects=True)
    sid2 = ctx.execute("SELECT id FROM session WHERE status='preparing'").fetchone()["id"]
    exp_s04 = _expected(ctx, "S04")
    p01 = prop_id_by_code(ctx, "P01")
    # 应有状态只看剧本顺序：P01 最近较早镜尾是 S03，P02 也是 S03（无论 S03 拍没拍）
    assert exp_s04[p01] == "打开，握在男主手中"
    assert exp_s04[p02] == "摊开，捧在男主手中"
    # 现场只拍过 S02：P01 还是初始、P02 是 S02 入账值，两者都与 S04 应有状态不符
    assert site_state(ctx, "P01") != exp_s04[p01]
    assert site_state(ctx, "P02") != exp_s04[p02]

    client.post(f"/sessions/{sid2}/reset",
                data={"prop_id": p01, "reported_state": exp_s04[p01]},
                follow_redirects=True)
    client.post(f"/sessions/{sid2}/reset",
                data={"prop_id": p02, "reported_state": exp_s04[p02]},
                follow_redirects=True)
    client.post(f"/sessions/{sid2}/start", follow_redirects=True)
    client.post(f"/sessions/{sid2}/finish", follow_redirects=True)
    # 按 S04 镜尾入账
    assert site_state(ctx, "P01") == "合上，装进风衣口袋"
    assert site_state(ctx, "P02") == "折好，装回风衣内袋"
    assert site_state(ctx, "P03") == "翻倒，茶水淌在书桌"  # S04 没用到，保持 S02 入账值


def test_only_one_active_session_at_a_time(client, ctx):
    s01 = shot_id_by_code(ctx, "S01")
    s02 = shot_id_by_code(ctx, "S02")
    client.post(f"/sessions/open/{s01}", follow_redirects=True)
    resp = client.post(f"/sessions/open/{s02}", follow_redirects=True)
    assert "一次只能拍一镜" in flash_texts(resp)
    assert ctx.execute("SELECT COUNT(*) AS c FROM session "
                       "WHERE status IN ('preparing','shooting')").fetchone()["c"] == 1
