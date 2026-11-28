"""场景四：访问约束——每条道具至多一条较早镜尾记录；更正只走相关分镜。"""
from conftest import prop_id_by_code, shot_id_by_code


def test_expected_lookup_reads_at_most_one_earlier_record(app, ctx):
    """用 EXPLAIN QUERY PLAN 验证“取最后较早变化”走索引且为 LIMIT 1 的单行子查询。"""
    s04 = shot_id_by_code(ctx, "S04")
    plan = ctx.execute(
        "EXPLAIN QUERY PLAN "
        "SELECT p.id, COALESCE((SELECT sp2.end_state FROM shot_prop sp2 "
        "  WHERE sp2.prop_id = p.id AND sp2.shot_id < ? "
        "  ORDER BY sp2.shot_id DESC LIMIT 1), p.initial_state) "
        "FROM shot_prop sp JOIN prop p ON p.id=sp.prop_id WHERE sp.shot_id=?",
        (s04, s04),
    ).fetchall()
    detail = " ".join(row["detail"] for row in plan)
    # 走为该访问模式建立的复合索引，而非全表扫描
    assert "idx_shot_prop_prop_shot" in detail
    assert "SCAN shot_prop" not in detail.replace("SEARCH", "")


def test_earlier_change_is_the_nearest_one_only(ctx):
    """P03 在 S01、S02 都有镜尾记录；查 S03 之外的“最近较早一条”只取 S02 那条。"""
    # S02 之后没有用到 P03 的镜；模拟新增 S05 使用 P03，其应有状态必须等于 S02 的镜尾
    cur = ctx.execute("INSERT INTO shot (seq, code, title) VALUES (5, 'S05', '补镜')")
    s05 = cur.lastrowid
    p03 = prop_id_by_code(ctx, "P03")
    ctx.execute("INSERT INTO shot_prop (shot_id, prop_id, end_state) VALUES (?, ?, ?)",
                (s05, p03, "碎了一地"))
    ctx.commit()
    row = ctx.execute(
        "SELECT (SELECT sp2.end_state FROM shot_prop sp2 "
        "  WHERE sp2.prop_id = ? AND sp2.shot_id < ? "
        "  ORDER BY sp2.shot_id DESC LIMIT 1) AS expected",
        (p03, s05)).fetchone()
    assert row["expected"] == "翻倒，茶水淌在书桌"  # 恰好一条：S02，而非 S01


def test_timeline_query_scopes_by_prop(ctx):
    """shots_touching_prop 的 SQL 带 prop_id 过滤，不访问其他道具的镜尾记录。"""
    p01 = prop_id_by_code(ctx, "P01")
    s04 = shot_id_by_code(ctx, "S04")
    plan = ctx.execute(
        "EXPLAIN QUERY PLAN SELECT s.* FROM shot_prop sp JOIN shot s ON s.id=sp.shot_id "
        "WHERE sp.prop_id=? ORDER BY s.seq", (p01,)).fetchall()
    detail = " ".join(r["detail"] for r in plan)
    assert "idx_shot_prop_prop_shot" in detail
    # 结果集本身也只含相关镜
    codes = [r["code"] for r in ctx.execute(
        "SELECT s.code FROM shot_prop sp JOIN shot s ON s.id=sp.shot_id "
        "WHERE sp.prop_id=? ORDER BY s.seq", (p01,)).fetchall()]
    assert codes == ["S01", "S03", "S04"]
    assert s04  # 占位，保持夹具引用清晰
