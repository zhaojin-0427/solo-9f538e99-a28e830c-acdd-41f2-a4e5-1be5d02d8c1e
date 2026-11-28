"""道具复位台 Flask 应用工厂。"""

from __future__ import annotations

import os

from flask import Flask

from . import db, domain, web


def create_app(test_config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "prop-table-dev-key"),
        DATABASE=os.environ.get("DATABASE", os.path.join(app.instance_path, "prop_table.sqlite3")),
    )
    if test_config:
        app.config.update(test_config)

    db.init_db(app)
    app.teardown_appcontext(db.close_db)
    app.register_blueprint(web.bp)
    app.register_error_handler(domain.DomainError, web.handle_domain_error)
    return app


def main() -> None:
    app = create_app()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)
