# 道具复位台

剧组跳拍时，下一镜常要把道具摆回剧情里的样子。这个 Flask 小站把**剧本**和**现场账**分开存：

- **剧本**：道具初始状态、按剧情编号的分镜、各镜用到的道具、镜尾变化。
- **现场账**：每件道具此刻在片场的真实状态。只由「复位登记」和「拍完入账」改动。

## 规则对应实现

| 需求 | 实现位置 |
| --- | --- |
| 现场从初始状态起账 | 建道具时写 `ledger`，`updated_by='init'`；改初始值不回写 |
| 选一镜取应有状态 | `domain.expected_for_shot`：对每件道具取剧情编号更早、`MAX(shot_story_no)` 的那条镜尾变化；无则初始状态 |
| 每件道具至多读一条较早记录 | `_EXPECTED_SQL` 里每件道具一个 `ORDER BY shot_story_no DESC LIMIT 1` 子查询，走 `idx_shot_changes_lookup(prop_id, shot_story_no DESC)` |
| 网页只列现场不符的道具 | `shot_detail.html` 只渲染 `overview.mismatches` |
| 逐件登记复位后实况 | `POST /shots/<id>/reset`，写现场账并留流水（含应有状态，便于核对） |
| 道具都就位才可开拍 | `start_take` 发现 mismatch 即 409 |
| 一次只拍一镜 | `takes` 上的部分唯一索引 `idx_takes_single_active`，domain 层再兜底 |
| 在拍时暂停复位 | `register_reset` 见到 active 拍次即 409 |
| 拍完按开拍时镜尾变化入账 | `start_take` 把镜尾快照进 `take_changes`；`finish_take` 只读快照 |
| 剧本更正不改现场状态 | 所有剧本写操作都不碰 `ledger` |
| 同一拍次重报不覆盖后来的复位 | `finish_take` 遇 `status='finished'` 直接返回，不再写账，只记重报次数 |
| 更正镜尾只访问相关分镜 | `_impacted_shots_after` 按 `shot_props.prop_id` 收窄，再用剧情编号过滤 |

## 启动

### Docker Compose（推荐）

```bash
docker compose up --build
# 打开 http://localhost:5000
```

数据在命名卷 `prop-data` 里（容器内 `/data/prop_table.sqlite3`），重建容器不丢账。

### 本地

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m app            # http://127.0.0.1:5000
# 或：gunicorn --bind 0.0.0.0:5000 wsgi:app
```

SQLite 文件默认放 `instance/prop_table.sqlite3`；可用 `DATABASE` 环境变量指定。

## 使用顺序

1. **道具册**：录入道具名称与初始状态，现场账自动从初始状态起。
2. **新增分镜**：填剧情编号、勾选用到的道具、只填这一镜结束时**确实变了**的道具的新状态。
3. **分镜页**：页面只列现场与应有状态不符的道具，布置员逐件填「复位后实况」并登记。
4. 全部就位后点「登记开拍」。在拍期间复位按钮禁用，直连请求也会被拒。
5. 「拍完，按快照入账」：按开拍时记下的镜尾变化更新现场账。
6. 回到总览，下一镜会以新账继续。旧拍次页面可重报，但不会覆盖之后的复位。

## 测试与核对

```bash
pip install -r requirements-dev.txt
pytest -q                       # 30 项：规则、并发、重启持久化、查询计划
python scripts/verify_flow.py   # 起真实 HTTP 服务，走三个核对场景
```

`scripts/verify_flow.py` 覆盖：试跳拍、开拍后改稿、旧拍次重报，逐条打印 PASS/FAIL。

## 已知边界

- 复位登记按「现场实况」记账：填错也会照实入账，页面会提示与应有状态不一致，可再次登记纠正。
- 拍完入账后若又发生复位，再重报旧拍次不会改账（符合要求）；但拍次自身不提供「撤销」。
- SQLite 单文件 + 单进程单 worker（多线程）部署；若要横向扩，需要换成服务型数据库。
- 未做登录鉴权，默认假设在剧组内网使用。
