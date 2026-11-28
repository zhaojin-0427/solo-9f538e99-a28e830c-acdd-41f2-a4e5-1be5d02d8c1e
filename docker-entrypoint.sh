#!/bin/sh
# 容器入口：幂等建表，可选写入演示数据，然后启动网页。
set -e

flask --app wsgi:app init-db

if [ "${SEED_DEMO:-1}" = "1" ]; then
  flask --app wsgi:app seed-demo
fi

# 单容器演示用 Flask 内建服务器（多 worker 会与 SQLite 写锁语义不匹配）
exec python -m flask --app wsgi:app run --host 0.0.0.0 --port 8000
