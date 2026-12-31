import os
import sqlite3
import sys
import tempfile

import pytest

_tmp = tempfile.mkdtemp(prefix="hauslib-test-")
os.environ["HAUSLIB_DB"] = os.path.join(_tmp, "import.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as hauslib  # noqa: E402


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = str(tmp_path / "library.db")
    monkeypatch.setattr(hauslib, "DB_PATH", path)
    monkeypatch.setattr(hauslib, "BACKUP_DIR", str(tmp_path / "backups"))
    return path


@pytest.fixture
def client(db_path):
    hauslib.ensure_schema()
    hauslib.app.config["TESTING"] = True
    return hauslib.app.test_client()


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn
