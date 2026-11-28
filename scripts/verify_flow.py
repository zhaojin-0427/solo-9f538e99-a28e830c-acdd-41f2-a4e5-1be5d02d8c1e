#!/usr/bin/env python3
"""端到端核对：起一个真实 HTTP 服务，用 urllib 走页面流程。

覆盖：试跳拍（试走一遍）、开拍后改稿、旧拍次重报。
运行：python scripts/verify_flow.py   （需要 Flask 可导入）
"""

from __future__ import annotations

import http.cookiejar
import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402

PASS: list[str] = []
FAIL: list[str] = []


def check(label: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(label)
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {label}" + (f" — {detail}" if detail else ""))


class Browser:
    def __init__(self, base: str):
        self.base = base
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar)
        )

    def get(self, path: str) -> str:
        with self.opener.open(self.base + path, timeout=5) as r:
            return r.read().decode()

    def post(self, path: str, data: dict) -> tuple[int, str, str]:
        body = urllib.parse.urlencode(data, doseq=True).encode()
        req = urllib.request.Request(self.base + path, data=body, method="POST")
        try:
            with self.opener.open(req, timeout=5) as r:
                return r.status, r.geturl(), r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, self.base + path, e.read().decode()


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="prop-verify-")
    app = create_app(
        {"DATABASE": os.path.join(tmp, "verify.sqlite3"), "SECRET_KEY": "verify"}
    )
    server = make_server("127.0.0.1", 0, app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.2)
    b = Browser(f"http://127.0.0.1:{port}")
    try:
        run(b)
    finally:
        server.shutdown()
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    if FAIL:
        print("失败项：", *FAIL, sep="\n  - ")
        return 1
    return 0


def run(b: Browser) -> None:
    # -------- 建道具 --------
    b.post("/props", {"name": "铜钥匙", "initial_state": "挂在门边", "notes": ""})
    b.post("/props", {"name": "灯笼", "initial_state": "熄灭", "notes": ""})
    props = b.get("/api/state")
    state = json.loads(props)
    pid = {p["name"]: p["id"] for p in state["props"]}
    check("两件道具均从初始状态起账",
          all(p["site_state"] == p["initial_state"] for p in state["props"]))

    # -------- 三镜剧本 --------
    b.post("/shots", {
        "story_no": "1", "title": "雨夜进门", "notes": "",
        "prop_ids": [str(pid["铜钥匙"])],
        f"end_change_{pid['铜钥匙']}": "插在锁上",
    })
    b.post("/shots", {
        "story_no": "2", "title": "进屋", "notes": "",
        "prop_ids": [str(pid["铜钥匙"]), str(pid["灯笼"])],
        f"end_change_{pid['铜钥匙']}": "放在桌上",
        f"end_change_{pid['灯笼']}": "点亮",
    })
    b.post("/shots", {
        "story_no": "3", "title": "读信", "notes": "",
        "prop_ids": [str(pid["铜钥匙"])],
    })
    state = json.loads(b.get("/api/state"))
    shot = {s["story_no"]: s["id"] for s in state["shots"]}
    check("三镜剧本按剧情编号建立", sorted(shot) == [1, 2, 3])

    # ============================================================
    # 场景 A：试跳拍（先模拟钥匙被借走，再按第 1 镜 → 第 2 镜走一遍）
    # ============================================================
    print("\n--- 场景 A：试跳拍 ---")
    # 场务误把钥匙挪走，现场账记实况“被借走”
    b.post(f"/shots/{shot[1]}/reset",
           {"prop_id": pid["铜钥匙"], "actual_state": "被借走"})
    body = b.get(f"/shots/{shot[1]}")
    check("第 1 镜只列出未就位的钥匙",
          "铜钥匙" in body and "登记复位" in body and "被借走" in body)
    check("第 1 镜：已就位道具/无关道具不列", "灯笼" not in body)

    status, _, body = b.post(f"/shots/{shot[1]}/start", {})
    check("未复位时开拍被拒", status == 409 and "还有道具未就位" in body,
          f"HTTP {status}")

    b.post(f"/shots/{shot[1]}/reset",
           {"prop_id": pid["铜钥匙"], "actual_state": "挂在门边"})
    status, take_url, body = b.post(f"/shots/{shot[1]}/start", {})
    token1 = re.search(r"/takes/([^/\"#?]+)", take_url).group(1)
    check("全部就位后可开拍", status == 200 and "第 1 镜" in body, take_url)
    check("开拍快照记下镜尾变化", "插在锁上" in body)

    b.post(f"/takes/{token1}/finish", {})
    state = json.loads(b.get("/api/state"))
    key_state = next(p["site_state"] for p in state["props"] if p["name"] == "铜钥匙")
    check("拍完按镜尾入账：钥匙=插在锁上", key_state == "插在锁上", key_state)

    body = b.get(f"/shots/{shot[2]}")
    check("第 2 镜现场已自动接上第 1 镜尾",
          "全部就位" in body and "登记复位" not in body)

    # ============================================================
    # 场景 B：开拍后改稿（第 2 镜，改钥匙镜尾）
    # ============================================================
    print("\n--- 场景 B：开拍后改稿 ---")
    b.post(f"/shots/{shot[2]}/start", {})
    state = json.loads(b.get("/api/state"))
    token2 = state["active_take"]["token"]
    check("第 2 镜开拍中", state["active_take"]["shot_story_no"] == 2)

    status, _, body = b.post(f"/shots/{shot[2]}/reset",
                             {"prop_id": pid["铜钥匙"], "actual_state": "乱放"})
    check("在拍时复位被暂停", status == 409 and "暂停复位" in body, f"HTTP {status}")

    # 开拍后把第 2 镜钥匙镜尾改成“掉在地上”
    b.post(f"/shots/{shot[2]}/edit", {
        "story_no": "2", "title": "进屋", "notes": "改稿",
        "prop_ids": [str(pid["铜钥匙"]), str(pid["灯笼"])],
        f"end_change_{pid['铜钥匙']}": "掉在地上",
        f"end_change_{pid['灯笼']}": "点亮",
    })
    state = json.loads(b.get("/api/state"))
    key_state = next(p["site_state"] for p in state["props"] if p["name"] == "铜钥匙")
    check("改稿不改现场账", key_state == "插在锁上", key_state)

    b.post(f"/takes/{token2}/finish", {})
    state = json.loads(b.get("/api/state"))
    vals = {p["name"]: p["site_state"] for p in state["props"]}
    check("拍完仍按开拍快照入账：钥匙=放在桌上", vals["铜钥匙"] == "放在桌上", vals["铜钥匙"])
    check("拍完仍按开拍快照入账：灯笼=点亮", vals["灯笼"] == "点亮", vals["灯笼"])

    # ============================================================
    # 场景 C：旧拍次重报
    # ============================================================
    print("\n--- 场景 C：旧拍次重报 ---")
    # 拍完后为第 3 镜复位（钥匙改成读信前需要的状态）
    b.post(f"/shots/{shot[3]}/reset",
           {"prop_id": pid["铜钥匙"], "actual_state": "放在桌上"})
    b.post(f"/shots/{shot[3]}/reset",
           {"prop_id": pid["铜钥匙"], "actual_state": "捏在手里"})
    state = json.loads(b.get("/api/state"))
    before = next(p["site_state"] for p in state["props"] if p["name"] == "铜钥匙")

    status, _, body = b.post(f"/takes/{token2}/finish", {})
    state = json.loads(b.get("/api/state"))
    after = next(p["site_state"] for p in state["props"] if p["name"] == "铜钥匙")
    check("旧拍次重报不会覆盖后来的复位", before == after == "捏在手里",
          f"{before} → {after}")
    check("页面提示重报已忽略", "早已入账" in body)

    # 再报一次早期的第 1 镜拍次，同样不能覆盖
    b.post(f"/takes/{token1}/finish", {})
    state = json.loads(b.get("/api/state"))
    after2 = next(p["site_state"] for p in state["props"] if p["name"] == "铜钥匙")
    check("更早拍次重报同样幂等", after2 == "捏在手里", after2)

    # 一次只拍一镜：第 3 镜当下应有“掉在地上”（B 场景改稿后的第 2 镜镜尾），
    # 先复位到位再开拍。
    b.post(f"/shots/{shot[3]}/reset",
           {"prop_id": pid["铜钥匙"], "actual_state": "掉在地上"})
    status, take_url3, body = b.post(f"/shots/{shot[3]}/start", {})
    check("第 3 镜就位后可重新开拍", status == 200, f"HTTP {status}")
    status, _, body = b.post(f"/shots/{shot[1]}/start", {})
    check("已有拍次时第二镜开拍被拒", status == 409 and "一次只能拍一镜" in body,
          f"HTTP {status}")


if __name__ == "__main__":
    raise SystemExit(main())
