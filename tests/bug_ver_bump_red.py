"""红测甲（signboard-bugfix-14）：再次正式上屏后 version 必须加一。

夹具：「再次上屏后 version 未加一」
- 同屏先做一次正式上屏，再做第二次正式上屏；
- 第二次返回值、正式区落库版本、在线求值版本必须全部递增到 v+1；
- 同屏正式区只允许一条正式发布（同票同事务删旧插新）；
- 事务中途失败必须整笔回滚：版本零增、正式行不丢、写锁释放。

修复口径：走甲路径——正式写入与 version 加一必须同票、同事务、跨表账实。
"""
from __future__ import annotations

import time

import pytest

from conftest import ids_by_code, login
from db import connect


def _official_row(client, headers, screen_id: int) -> dict:
    rows = client.get("/api/publish/official", headers=headers).json()["items"]
    rows = [r for r in rows if r["screen_id"] == screen_id]
    assert len(rows) == 1, f"同屏正式区应仅一条正式发布，实际 {len(rows)} 条"
    return rows[0]


def _payload(ids: dict, summary: str) -> dict:
    return {
        "screen_id": ids["screen_id"],
        "playlist_id": ids["playlist_id"],
        "window_id": ids["window_id"],
        "summary": summary,
    }


def test_republish_must_bump_version(client):
    """失败测甲：再次上屏后正式 version 仍旧。"""
    h = login(client, "admin", "admin123")
    ids = ids_by_code(client, h, "scr_lobby_main", "pl_lobby_day", "win_workday")
    screen_id = ids["screen_id"]

    first = client.post("/api/publish/official", headers=h, json=_payload(ids, "再次上屏·第一次"))
    assert first.status_code == 200, first.text
    v1 = first.json()["version"]

    second = client.post("/api/publish/official", headers=h, json=_payload(ids, "再次上屏·第二次"))
    assert second.status_code == 200, second.text
    v2 = second.json()["version"]

    # 1) 接口返回版本必须递增
    assert v2 == v1 + 1, f"再次上屏 version 未加一：{v1} -> {v2}"

    # 2) 正式区落库版本与返回值同票一致，且同屏仅一条正式行
    row = _official_row(client, h, screen_id)
    assert row["version"] == v2, "正式区落库版本与发布响应不一致，账实不符"
    assert row["summary"] == "再次上屏·第二次"

    # 3) 在线求值读到的必须是升版后的同一份正式发布（历史与求值同源的甲侧）
    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": screen_id, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200, ev.text
    assert ev.json()["source"] == "publication"
    assert ev.json()["version"] == v2, "求值仍读到旧版本，正式写入与版本未同票"


def test_failed_txn_rolls_back_with_zero_version_growth(client, monkeypatch):
    """甲路径事务护栏：事务中途异常必须整笔回滚，版本零增、正式行零失。"""
    h = login(client, "admin", "admin123")
    ids = ids_by_code(client, h, "scr_lobby_main", "pl_lobby_day", "win_workday")
    screen_id = ids["screen_id"]

    first = client.post("/api/publish/official", headers=h, json=_payload(ids, "护栏·第一次"))
    assert first.status_code == 200, first.text
    v_before = first.json()["version"]
    row_before = _official_row(client, h, screen_id)

    real_time = time.time
    calls = {"n": 0}

    def flaky_time():
        # 发布事务内第二次取时（INSERT published_at）抛错，强制事务回滚
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("模拟同事务写入失败")
        return real_time()

    monkeypatch.setattr("publish_svc.time.time", flaky_time)
    with pytest.raises(Exception):
        client.post("/api/publish/official", headers=h, json=_payload(ids, "护栏·应回滚"))
    monkeypatch.setattr("publish_svc.time.time", real_time)

    # 整笔回滚：正式行仍在、版本零增
    row_after = _official_row(client, h, screen_id)
    assert row_after["id"] == row_before["id"]
    assert row_after["version"] == v_before, "失败事务后版本发生变化，未做到整笔回滚零增"
    assert row_after["summary"] == "护栏·第一次"

    # 写锁必须已释放，后续发布可正常取得锁并继续升版
    again = client.post("/api/publish/official", headers=h, json=_payload(ids, "护栏·恢复发布"))
    assert again.status_code == 200, again.text
    assert again.json()["version"] == v_before + 1

    with connect() as conn:
        left = conn.execute(
            "SELECT COUNT(*) c FROM write_locks WHERE lock_key=?",
            (f"publish:{screen_id}",),
        ).fetchone()["c"]
    assert left == 0, "事务失败后写锁残留，互斥未释放"
