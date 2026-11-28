"""signboard-bugfix-14 红测共享夹具：每个用例独立临时库。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

from db import init_db  # noqa: E402
from app import app  # noqa: E402


@pytest.fixture()
def fresh_db(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    monkeypatch.setattr("db.DB_PATH", db)
    monkeypatch.setattr("db.DATA", tmp_path)
    if db.exists():
        db.unlink()
    init_db()
    return tmp_path


@pytest.fixture()
def client(fresh_db):
    with TestClient(app) as c:
        yield c


def login(c: TestClient, username: str = "writer", password: str = "writer123") -> dict:
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def ids_by_code(c: TestClient, h: dict, screen_code: str, playlist_code: str, window_code: str) -> dict:
    screens = c.get("/api/screens", headers=h).json()["items"]
    playlists = c.get("/api/playlists", headers=h).json()["items"]
    windows = c.get("/api/windows", headers=h).json()["items"]
    return {
        "screen_id": next(s["id"] for s in screens if s["code"] == screen_code),
        "playlist_id": next(p["id"] for p in playlists if p["code"] == playlist_code),
        "window_id": next(w["id"] for w in windows if w["code"] == window_code),
    }
