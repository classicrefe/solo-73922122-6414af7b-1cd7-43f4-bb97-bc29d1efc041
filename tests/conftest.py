"""pytest 全局夹具：每个测试用独立临时 SQLite，并在导入应用前注入路径。"""
import importlib
import os
import sys
import tempfile

import pytest

# 保证可以 import app（从仓库根目录运行 pytest 时通常已经在 path 上）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("BROADCAST_DB_PATH", str(db_file))

    # 清掉已导入的 app 模块，使 config 重新读取环境变量
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]

    from app.main import app  # noqa: E402
    from app.db import init_db  # noqa: E402
    from app import service  # noqa: E402

    init_db()
    service.seed_if_empty()

    from fastapi.testclient import TestClient  # noqa: E402

    with TestClient(app) as c:
        yield c
