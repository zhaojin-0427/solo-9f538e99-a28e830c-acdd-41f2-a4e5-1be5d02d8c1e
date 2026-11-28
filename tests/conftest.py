"""pytest 夹具：临时 SQLite 库 + Flask 测试客户端 + 演示数据。"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402
from app.db import get_db, init_db  # noqa: E402
from app.seed import seed_demo  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    db_path = tmp_path / "test.sqlite"
    application = create_app({"TESTING": True, "DATABASE": str(db_path)})
    with application.app_context():
        init_db(get_db())
        seed_demo(get_db())
    yield application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def ctx(app):
    with app.app_context():
        yield get_db()


def shot_id_by_code(conn, code: str) -> int:
    return conn.execute("SELECT id FROM shot WHERE code = ?", (code,)).fetchone()["id"]


def prop_id_by_code(conn, code: str) -> int:
    return conn.execute("SELECT id FROM prop WHERE code = ?", (code,)).fetchone()["id"]


def site_state(conn, prop_code: str) -> str:
    return conn.execute(
        "SELECT ss.state FROM site_state ss JOIN prop p ON p.id = ss.prop_id "
        "WHERE p.code = ?",
        (prop_code,),
    ).fetchone()["state"]


def flash_texts(resp) -> str:
    return resp.data.decode("utf-8")
