from __future__ import annotations

import os
import pathlib
import sys
import tempfile

import pytest

BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

# Point the app at a throw-away DB before app.config is imported.
TEST_DB = pathlib.Path(tempfile.mkdtemp(prefix="sparemap-test-")) / "sparemap.db"
os.environ["SPAREMAP_DB"] = str(TEST_DB)

from fastapi.testclient import TestClient  # noqa: E402

from app import config  # noqa: E402
from app.db import connect, init_schema  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_if_empty  # noqa: E402


@pytest.fixture()
def client():
    path = str(config.DB_PATH)
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except FileNotFoundError:
            pass
    conn = connect()
    try:
        init_schema(conn)
        conn.commit()
    finally:
        conn.close()
    seed_if_empty()
    with TestClient(app) as c:
        yield c
