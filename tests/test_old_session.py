"""场景三：旧拍次重报——入账后再报不能覆盖后来的复位与现场账。"""
from conftest import flash_texts, prop_id_by_code, shot_id_by_code, site_state


def _shoot_s02(client, ctx):
    """完整走完 S02：立账 -> 按应有状态复位 -> 开拍 -> 入账，返回拍次 id。"""
    s02 = shot_id_by_code(ctx, "S02")
    client.post(f"/sessions/open/{s02}", follow_redirects=True)
    sid = ctx.execute("SELECT id FROM session WHERE status='preparing'").fetchone()["id"]
    expected = {r["prop_id"]: r["expected_state"] for r in ctx.execute(
        """
        SELECT sp.prop_id,
               COALESCE((SELECT sp2.end_state FROM shot_prop sp2
                          WHERE sp2.prop_id = sp.prop_id AND sp2.shot_id < sp.shot_id
                          ORDER BY sp2.shot_id DESC LIMIT 1),
                        p.initial_state) AS expected_state
          FROM shot_prop sp JOIN prop p ON p.id=sp.prop_id
          JOIN shot s ON s.id=sp.shot_id WHERE s.code='S02'
        """).fetchall()}
    for pid, state in expected.items():
        client.post(f"/sessions/{sid}/reset",
                    data={"prop_id": pid, "reported_state": state},
                    follow_redirects=True)
    client.post(f"/sessions/{sid}/start", follow_redirects=True)
    client.post(f"/sessions/{sid}/finish", follow_redirects=True)
    return sid


def test_done_session_cannot_accept_reports(client, ctx):
    # 先完整拍完 S02
    sid = _shoot_s02(client, ctx)
    assert ctx.execute("SELECT status FROM session WHERE id=?", (sid,)).fetchone()["status"] == "done"
    p02_after_finish = site_state(ctx, "P02")

    # 旧拍次重报：直接被拒，现场账不变
    p02 = prop_id_by_code(ctx, "P02")
    resp = client.post(f"/sessions/{sid}/reset",
                       data={"prop_id": p02, "reported_state": "旧拍次重报试图覆盖"},
                       follow_redirects=True)
    assert "暂停复位登记" in flash_texts(resp)
    assert site_state(ctx, "P02") == p02_after_finish
    # S02 中仅 P03 一件需要复位（P02 初始即一致），旧拍次登记条数不增加
    assert ctx.execute("SELECT COUNT(*) AS c FROM reset_report WHERE session_id=?",
                       (sid,)).fetchone()["c"] == 1


def test_later_reset_not_overwritten_by_old_session_attempt(client, ctx):
    """拍完 S02 后，新拍次 S03 里做了复位；旧 S02 拍次任何操作都不能覆盖它。"""
    # 拍 S02 入账
    old_sid = _shoot_s02(client, ctx)

    # 新拍次 S03：P02 应有状态取 S02 镜尾“摊开，掉在地上”，现场也正是该值 -> 实际无不符；
    # 人为先把 P02 现场改乱（模拟被人碰过），再登记复位
    p02 = prop_id_by_code(ctx, "P02")
    ctx.execute("UPDATE site_state SET state='被人揉皱' WHERE prop_id=?", (p02,))
    ctx.commit()

    s03 = shot_id_by_code(ctx, "S03")
    client.post(f"/sessions/open/{s03}", follow_redirects=True)
    new_sid = ctx.execute("SELECT id FROM session WHERE status='preparing'").fetchone()["id"]
    client.post(f"/sessions/{new_sid}/reset",
                data={"prop_id": p02, "reported_state": "摊开，掉在地上"},
                follow_redirects=True)
    assert site_state(ctx, "P02") == "摊开，掉在地上"

    # 对旧拍次的各种写操作全部被挡，后来的复位保持不变
    resp = client.post(f"/sessions/{old_sid}/reset",
                       data={"prop_id": p02, "reported_state": "旧账覆盖尝试"},
                       follow_redirects=True)
    assert "暂停复位登记" in flash_texts(resp)
    assert site_state(ctx, "P02") == "摊开，掉在地上"

    resp = client.post(f"/sessions/{old_sid}/start", follow_redirects=True)
    assert "不在布置中" in flash_texts(resp)
    resp = client.post(f"/sessions/{old_sid}/finish", follow_redirects=True)
    assert "不在拍摄中" in flash_texts(resp)
    assert site_state(ctx, "P02") == "摊开，掉在地上"
    # 旧拍次 S02 的登记条数（仅 P03 一件）没有增加
    assert ctx.execute("SELECT COUNT(*) AS c FROM reset_report WHERE session_id=?",
                       (old_sid,)).fetchone()["c"] == 1
