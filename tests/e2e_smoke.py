"""端到端冒烟：对运行中的 Flask 服务走完整跳拍/改稿/重报流程，并直连 SQLite 核对。"""
import http.cookiejar
import os
import sqlite3
import sys
import urllib.parse
import urllib.request

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:5011")
DB = os.environ["DATABASE_PATH"]


def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


def q(sql, args=()):
    with conn() as c:
        return c.execute(sql, args).fetchall()


def q1(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


class Browser:
    """带 cookie 罐、自动跟随 302 的最小浏览器，保证 flash 消息不丢。"""

    def __init__(self):
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar))

    def post(self, path, data=None):
        body = urllib.parse.urlencode(data or {}).encode()
        req = urllib.request.Request(BASE + path, data=body, method="POST")
        with self.opener.open(req) as resp:
            return resp.status, resp.read().decode()

    def get(self, path):
        with self.opener.open(BASE + path) as resp:
            return resp.status, resp.read().decode()


def site(code):
    return q1("SELECT ss.state FROM site_state ss JOIN prop p ON p.id=ss.prop_id "
              "WHERE p.code=?", (code,))["state"]


def main():
    b = Browser()
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        mark = "PASS" if cond else "FAIL"
        if not cond:
            ok = False
        print(f"[{mark}] {name} {detail}")

    s02 = q1("SELECT id FROM shot WHERE code='S02'")["id"]
    p03 = q1("SELECT id FROM prop WHERE code='P03'")["id"]
    p02 = q1("SELECT id FROM prop WHERE code='P02'")["id"]

    # 1) 选 S02 立账，页面只列 1 件不符（P03）
    sc, html = b.post(f"/sessions/open/{s02}")
    check("选镜立账返回200", sc == 200)
    check("页面提示1件不符", "还有 1 件道具未就位" in html)
    check("不符道具是P03茶杯", "P03" in html and "不符" in html)
    check("一致的P02不给复位表单",
          f'name="prop_id" value="{p02}"' not in html)
    sess = q1("SELECT id FROM session WHERE status='preparing'")["id"]

    # 2) 未就位开拍被拒
    sc, html = b.post(f"/sessions/{sess}/start")
    check("未就位开拍被拒", "还有道具未就位" in html)
    check("拍次仍为布置中",
          q1("SELECT status FROM session WHERE id=?", (sess,))["status"] == "preparing")

    # 3) 复位 P03
    sc, html = b.post(f"/sessions/{sess}/reset",
                      {"prop_id": p03, "reported_state": "空杯，放在书桌右侧"})
    check("复位登记成功", "复位已登记并写入现场账" in html)
    check("现场账已更新为复位值", site("P03") == "空杯，放在书桌右侧")

    # 4) 同拍次重报不能覆盖
    sc, html = b.post(f"/sessions/{sess}/reset",
                      {"prop_id": p03, "reported_state": "想覆盖"})
    check("同拍次重报被拒", "已登记过复位" in html)
    check("现场未被覆盖", site("P03") == "空杯，放在书桌右侧")

    # 5) 就位开拍
    sc, html = b.post(f"/sessions/{sess}/start")
    check("就位后开拍成功", "已开拍" in html)
    check("状态变为在拍",
          q1("SELECT status FROM session WHERE id=?", (sess,))["status"] == "shooting")

    # 6) 在拍中复位暂停
    sc, html = b.post(f"/sessions/{sess}/reset",
                      {"prop_id": p03, "reported_state": "x"})
    check("在拍中复位被暂停", "暂停复位登记" in html)
    check("现场仍为复位值", site("P03") == "空杯，放在书桌右侧")

    # 7) 开拍后改稿，现场不变；快照保留旧值
    sc, html = b.post(f"/props/{p03}/shot/{s02}",
                      {"end_state": "【改稿】杯子碎了", "note": "临时改"})
    check("改稿成功", "镜尾变化已更正" in html)
    check("改稿不触碰现场", site("P03") == "空杯，放在书桌右侧")
    snap = q1("SELECT end_state FROM session_snapshot WHERE session_id=? AND prop_id=?",
              (sess, p03))["end_state"]
    check("开拍快照冻结旧镜尾", snap == "翻倒，茶水淌在书桌", f"快照={snap}")

    # 8) 拍完入账，按冻结值而非改稿值
    sc, html = b.post(f"/sessions/{sess}/finish")
    check("拍完入账成功", "已按开拍时记下的镜尾变化更新现场账" in html)
    check("入账用冻结旧值", site("P03") == "翻倒，茶水淌在书桌", f"现场={site('P03')}")
    check("剧本保留改稿新值",
          q1("SELECT sp.end_state FROM shot_prop sp JOIN shot s ON s.id=sp.shot_id "
             "JOIN prop p ON p.id=sp.prop_id WHERE s.code='S02' AND p.code='P03'")
          ["end_state"] == "【改稿】杯子碎了")

    # 9) 旧拍次重报被拒，不覆盖
    sc, html = b.post(f"/sessions/{sess}/reset",
                      {"prop_id": p03, "reported_state": "旧账重报"})
    check("旧拍次重报被拒", "暂停复位登记" in html)
    check("现场保持入账值", site("P03") == "翻倒，茶水淌在书桌")
    check("旧拍次登记条数不增加",
          q1("SELECT COUNT(*) c FROM reset_report WHERE session_id=?",
             (sess,))["c"] == 1)

    # 10) 一次只能拍一镜：再立账（当前无活跃拍次，可以开新账）
    s04 = q1("SELECT id FROM shot WHERE code='S04'")["id"]
    sc, html = b.post(f"/sessions/open/{s04}")
    check("可开新拍次", sc == 200)
    # 应有状态按剧本顺序：P03 不在 S04；P01/P02 取 S03 镜尾
    rows = {r["prop_code"]: r for r in q(
        """SELECT p.code prop_code,
           COALESCE((SELECT sp2.end_state FROM shot_prop sp2
              WHERE sp2.prop_id=p.id AND sp2.shot_id<sp.shot_id
              ORDER BY sp2.shot_id DESC LIMIT 1), p.initial_state) expected_state
           FROM shot_prop sp JOIN prop p ON p.id=sp.prop_id WHERE sp.shot_id=?""",
        (s04,))}
    check("S04 P01应有状态取S03镜尾",
          rows["P01"]["expected_state"] == "打开，握在男主手中")
    check("S04 P02应有状态取S03镜尾",
          rows["P02"]["expected_state"] == "摊开，捧在男主手中")
    # 第二镜立账期间不能再开第三账
    sc, html = b.post(f"/sessions/open/{s02}")
    check("一次只拍一镜被拦截", "一次只能拍一镜" in html)

    print("\n" + ("全部通过 ✅" if ok else "存在失败 ❌"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
