"""场景二：开拍后改稿——剧本更正不改现场状态，且不影响已冻结的拍次。"""
from conftest import flash_texts, prop_id_by_code, shot_id_by_code, site_state


def _prepare_and_start_s01(client, ctx):
    """S01 之前无镜尾变化，应有状态=初始状态，现场本就一致：可直接开拍。"""
    s01 = shot_id_by_code(ctx, "S01")
    client.post(f"/sessions/open/{s01}", follow_redirects=True)
    sid = ctx.execute("SELECT id FROM session WHERE status='preparing'").fetchone()["id"]
    client.post(f"/sessions/{sid}/start", follow_redirects=True)
    assert ctx.execute("SELECT status FROM session WHERE id=?", (sid,)).fetchone()["status"] == "shooting"
    return sid


def test_script_change_after_start_uses_snapshot(client, ctx):
    sid = _prepare_and_start_s01(client, ctx)
    p01 = prop_id_by_code(ctx, "P01")
    assert site_state(ctx, "P01") == "合上，指针停在 09:15"  # 开拍前现场未被改稿触碰

    # 开拍后改稿：把 S01 的 P01 镜尾状态改掉
    s01 = shot_id_by_code(ctx, "S01")
    client.post(f"/props/{p01}/shot/{s01}",
                data={"end_state": "【改稿】打开，挂在怀表架上", "note": "导演临时改"},
                follow_redirects=True)
    # 改稿动作不触碰现场状态
    assert site_state(ctx, "P01") == "合上，指针停在 09:15"

    # 拍完入账仍按开拍时冻结的旧镜尾变化，而非改稿后的新值
    client.post(f"/sessions/{sid}/finish", follow_redirects=True)
    assert site_state(ctx, "P01") == "打开，平放在书桌中央"
    assert ctx.execute(
        "SELECT end_state FROM shot_prop WHERE shot_id=? AND prop_id=?",
        (s01, p01)).fetchone()["end_state"] == "【改稿】打开，挂在怀表架上"


def test_prop_initial_correction_never_touches_site_state(client, ctx):
    p02 = prop_id_by_code(ctx, "P02")
    before = site_state(ctx, "P02")
    client.post(f"/props/{p02}/correct",
                data={"name": "情书", "initial_state": "【更正】封口未拆，放抽屉"},
                follow_redirects=True)
    assert site_state(ctx, "P02") == before  # 现场账纹丝不动
    row = ctx.execute("SELECT initial_state FROM prop WHERE id=?", (p02,)).fetchone()
    assert row["initial_state"] == "【更正】封口未拆，放抽屉"

    # 新立账时，无较早变化的道具按更正后的初始状态推算
    s02 = shot_id_by_code(ctx, "S02")
    client.post(f"/sessions/open/{s02}", follow_redirects=True)
    # P02 的应有状态：S02 之前没有任何镜尾记录 -> 用更正后的初始状态
    row = ctx.execute(
        """
        SELECT COALESCE((SELECT sp2.end_state FROM shot_prop sp2
                          WHERE sp2.prop_id = sp.prop_id AND sp2.shot_id < sp.shot_id
                          ORDER BY sp2.shot_id DESC LIMIT 1),
                        p.initial_state) AS expected_state
          FROM shot_prop sp JOIN prop p ON p.id=sp.prop_id
          JOIN shot s ON s.id=sp.shot_id
         WHERE s.code='S02' AND p.code='P02'
        """).fetchone()
    assert row["expected_state"] == "【更正】封口未拆，放抽屉"


def test_correction_page_only_touches_related_shots(client, ctx):
    """道具时间线接口只返回与该道具有关的分镜。"""
    p03 = prop_id_by_code(ctx, "P03")
    resp = client.get(f"/props/{p03}")
    text = flash_texts(resp)
    assert "S01" in text and "S02" in text   # P03 出现在 S01、S02
    assert "S03" not in text and "S04" not in text  # 不相关镜不出现
