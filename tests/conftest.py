import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DEMO_STAGE_DELAY_MS"] = "0"

from app import config, db  # noqa: E402


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    """Isolated SQLite DB seeded from data/*.csv."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(config, "DEMO_STAGE_DELAY_MS", 0)
    db.init()
    db.reset()
    return db
