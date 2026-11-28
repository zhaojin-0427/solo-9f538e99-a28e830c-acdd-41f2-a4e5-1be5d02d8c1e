# 道具复位台（Prop Reset Board）

剧组跳着拍时，下一镜常要把道具摆回剧情里的样子。本系统用 Flask + SQLite 管理
**剧本分镜**、**道具初始/镜尾状态**和**现场道具账**，自动推算每一镜每件道具的
“应有状态”，只列现场不符的道具，布置员逐件登记复位；全部就位才能开拍，一次只拍一镜。

## 一、业务规则与实现位置

| 需求 | 实现方式 |
| --- | --- |
| 录入道具初始状态 | `prop` 表；录入即在 `site_state` 按初始状态起账（`services.create_prop`） |
| 按剧情编号的分镜、各镜道具及镜尾变化 | `shot` / `shot_prop` 表（`shot_prop` 一行即一条镜尾状态记录） |
| 现场从初始状态起账 | 建道具时写 `site_state` |
| 选一镜，按“该镜之前最后一次变化”取应有状态，无变化用初始状态 | 关联子查询 `... WHERE sp2.prop_id=p.id AND sp2.shot_id<本镜 ORDER BY sp2.shot_id DESC LIMIT 1`，外层 `COALESCE(..., initial_state)`，见 `services.EXPECTED_SELECT` |
| 网页只列现场不符的道具 | `services.mismatched_props` / 拍次页只对不符项渲染登记表单 |
| 逐件登记复位实况 | `services.register_reset`，写 `reset_report` 并更新 `site_state` |
| 都就位才可开拍 | `services.start_session` 校验全部 `site_state == expected_state`，否则拒绝 |
| 一次只拍一镜 | 全局至多一个 `preparing/shooting` 拍次（`open_session` 拦截） |
| 在拍时暂停复位 | 仅 `preparing` 状态接受复位登记，`shooting/done` 一律拒绝 |
| 拍完按开拍时记下的镜尾变化更新现场 | 开拍瞬间把当时的 `shot_prop` 冻结进 `session_snapshot`，拍完 `finish_session` 只按快照更新 |
| 剧本更正不改现场状态 | 道具/镜尾更正只写 `prop` / `shot_prop`，不触碰 `site_state` |
| 同一拍次报完入账后再报不能覆盖后来的复位 | `reset_report UNIQUE(session_id, prop_id)` + 登记前查重；`done/shooting` 拍次拒绝一切写入 |
| 查一镜时每件道具至多读取一条较早镜尾记录 | 子查询 `LIMIT 1`，并由 `idx_shot_prop_prop_shot(prop_id, shot_id)` 支撑，命中即停 |
| 更正镜尾只访问与改动道具有关的分镜 | `services.shots_touching_prop(prop_id)`，SQL 带 `WHERE sp.prop_id=?`，只返回相关镜 |

### 拍次状态机

```
选镜立账 ──► preparing（布置中，可逐件复位/撤销）
              │ 全部就位，start
              ▼
           shooting（在拍，复位暂停；开拍时已冻结镜尾快照）
              │ finish
              ▼
             done（已拍入账，按快照更新现场，登记永久不可改）
```

## 二、目录结构

```
app/
  __init__.py      Flask 应用工厂、路由、CLI（init-db / seed-demo）
  db.py            SQLite 连接（惰性建连）与建表脚本
  services.py      全部业务规则（道具/分镜/应有状态/拍次/复位）
  seed.py          演示数据（3 道具 4 分镜，含跨镜变化）
  templates/       Jinja2 中文界面
tests/
  conftest.py
  test_jump_shoot.py      试跳拍 + 开拍门槛 + 不可覆盖 + 单拍次
  test_script_change.py   开拍后改稿 / 初始状态更正不碰现场 / 更正只看相关镜
  test_old_session.py     旧拍次重报被拒、不覆盖后来的复位
  test_access_pattern.py  LIMIT 1 与复合索引的 EXPLAIN QUERY PLAN 核对
  e2e_smoke.py            对运行中服务的端到端冒烟（27 项）
Dockerfile / docker-compose.yml / docker-entrypoint.sh / wsgi.py
```

## 三、本地运行（无 Docker）

```bash
pip install -r requirements.txt
export FLASK_APP=wsgi:app
flask init-db          # 幂等建表
flask seed-demo        # 可选：写入演示数据
flask run --port 8000
# 浏览器打开 http://127.0.0.1:8000
```

数据库路径由环境变量 `DATABASE_PATH` 控制，默认 `instance/props.sqlite`。

## 四、Docker Compose 启动

```bash
docker compose up --build
# 打开 http://localhost:8000
```

- 容器入口先 `init-db`，再按 `SEED_DEMO`（默认 `1`）写演示数据，均为幂等。
- SQLite 文件放在命名卷 `prop_data`（容器内 `/data/props.sqlite`），重启不丢数据。
- 不想要演示数据：`SEED_DEMO=0 docker compose up --build`。

## 五、核对与实测

### 自动化测试

```bash
pytest                  # 12 个单元/规则测试
python tests/e2e_smoke.py   # 对运行中的服务做端到端核对（需先起服务）
```

### 三个指定场景的实测结论

1. **试跳拍**：先拍剧情 S02 再跳拍 S04。S02 中 P02（情书）之前无镜尾记录，
   应有状态回落为其初始状态、本就一致，页面只列 P03（茶杯）1 件不符；
   未就位开拍被拒；逐件复位后开拍、入账，现场按 S02 镜尾更新，未用到的 P01 不变。
   S04 的应有状态严格按**剧本顺序**取最近前镜（S03）的镜尾，与 S03 是否实拍无关。
2. **开拍后改稿**：开拍后把 S02 中 P03 的镜尾改成“杯子碎了”，现场状态不变；
   拍完入账仍写入开拍时冻结的旧值“翻倒，茶水淌在书桌”，剧本则保留改稿新值。
   更正道具初始状态同样只影响以后推算，不动当前现场账。
3. **旧拍次重报**：拍次 `done` 后对其再报复位被直接拒绝（“暂停复位登记”），
   现场账与该拍次的登记条数都不变；新拍次里的后来复位不会被旧拍次任何操作覆盖。

实测：`pytest` 12/12 通过；`e2e_smoke.py` 27/27 通过。

## 六、待补项 / 已知边界

- 本环境未安装 Docker 守护进程，`docker compose up` 仅做了 compose/entrypoint
  静态校验，未做容器内实跑；需在有 Docker 的机器上执行一次确认。
- 为贴合 SQLite 单文件语义，容器用 Flask 内建服务器单进程运行；生产多 worker
  部署应换 gunicorn/uwsgi 并评估 SQLite 写锁，或迁移到 Postgres。
- 状态用自由文本精确匹配（区分措辞/空格）；如需“同义状态”需另加状态字典。
- 未做用户登录与权限、操作审计导出、数据删除/分镜重排等功能，按需再扩。
