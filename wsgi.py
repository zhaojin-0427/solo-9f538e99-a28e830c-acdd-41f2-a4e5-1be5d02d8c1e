#!/usr/bin/env python3
"""生产启动：0.0.0.0:5000，SQLite 文件放 /data。"""

import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")))
