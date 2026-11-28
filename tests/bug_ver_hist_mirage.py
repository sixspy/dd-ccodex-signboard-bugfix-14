"""红测乙（signboard-bugfix-14）：历史对账不得把未升版发布刷成假绿。

夹具：「再次上屏后 version 未加一」制造一笔未升版的正式发布。
- 变更历史对每次正式上屏必须带版本快照（version/screen_id）与对账结论 aligned；
- 未升版发布、同屏断序版本必须被对账标红（aligned=False），禁止假绿；
- 历史侧最新版本与在线求值版本必须同源一致；
- 总览必须暴露未对齐笔数，假绿不得在总览页被安置成绿。
"""
from __future__ import annotations

from conftest import ids_by_code, login
from db import connect


def _ensure_history_snapshot_columns() -> None:
    """红测自身的 mirage 注入助手：缺列即补列（修复后由正式 schema 提供）。"""
    with connect() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(change_history)").fetchall()}
        if "version" not in cols:
            conn.execute("ALTER TABLE change_history ADD COLUMN version INTEGER")
        if "screen_id" not in cols:
            conn.execute("ALTER TABLE change_history ADD COLUMN screen_id INTEGER")
        conn.commit()


def _inject_mirage(screen_id: int, version: int, detail: str) -> int:
    """直接落一笔带版本快照但断序的历史，模拟历史侧假绿素材。"""
    _ensure_history_snapshot_columns()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO change_history(entity_kind,entity_id,action,detail,actor,created_at,"
            "version,screen_id) VALUES('publication',?,'publish_official',?,'writer',?,?,?)",
            (999000 + version, detail, 0.0, version, screen_id),
        )
        conn.commit()
        return cur.lastrowid


def _publish(client, headers, ids, summary):
    r = client.post(
        "/api/publish/official",
        headers=headers,
        json={
            "screen_id": ids["screen_id"],
            "playlist_id": ids["playlist_id"],
            "window_id": ids["window_id"],
            "summary": summary,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def _publication_history(client, headers, screen_id: int) -> list[dict]:
    items = client.get("/api/history", headers=headers).json()["items"]
    pubs = [
        h
        for h in items
        if h.get("entity_kind") == "publication"
        and h.get("action") in ("publish_official", "promote_shadow")
        and h.get("screen_id") == screen_id
    ]
    assert pubs, "正式上屏必须在变更历史留痕且带 screen_id 版本快照"
    return pubs


def test_unsnapped_or_unbumped_publish_cannot_be_green(client):
    """失败测乙：历史把未升版发布当成已对齐假绿。"""
    h = login(client, "admin", "admin123")
    ids = ids_by_code(client, h, "scr_lobby_main", "pl_lobby_day", "win_workday")
    screen_id = ids["screen_id"]

    p1 = _publish(client, h, ids, "对账·第一次")
    p2 = _publish(client, h, ids, "对账·第二次")

    history = _publication_history(client, h, screen_id)
    latest = history[0]

    # 历史必须保存版本快照，且最新一笔与正式区/响应同票
    assert latest.get("version") is not None, "历史缺少版本快照，无法对账"
    assert latest["version"] == p2["version"], "历史版本快照与发布响应不同源"

    # 埋雷状态下 p2.version == p1.version，对账必须标红而不是刷绿
    aligned_flags = [h.get("aligned") for h in history]
    assert all(flag is not None for flag in aligned_flags), "历史必须给出明确对账结论 aligned"
    if p2["version"] == p1["version"]:
        assert latest["aligned"] is False, "未升版发布被历史刷成假绿"
    # 修复后口径：每一笔都应对齐
    assert all(aligned_flags), f"存在未对齐的发布历史：{aligned_flags}"


def test_injected_mirage_version_is_flagged_red(client):
    """假绿跨服务安置收束：历史侧断序 mirage 快照必须被对账识别为未对齐。"""
    h = login(client, "admin", "admin123")
    ids = ids_by_code(client, h, "scr_lobby_main", "pl_lobby_day", "win_workday")
    screen_id = ids["screen_id"]

    p = _publish(client, h, ids, "对账·基线")
    # 注入一笔同屏、版本不连续（回跳）的历史快照
    mirage_id = _inject_mirage(screen_id, p["version"] - 1, "历史 mirage 断序快照")

    items = client.get("/api/history", headers=h).json()["items"]
    mirage = next(h for h in items if h["id"] == mirage_id)
    assert mirage.get("aligned") is False, "断序版本快照被历史当成已对齐（假绿）"

    # 总览必须把未对齐笔数暴露出来，禁止在总览页安置成绿
    dash = client.get("/api/dashboard", headers=h).json()
    assert "misaligned_history" in dash, "总览缺少未对齐历史计数"
    assert dash["misaligned_history"] >= 1, "总览把未对齐历史隐藏成绿"


def test_evaluate_and_history_read_same_source_version(client):
    """历史与求值同源：两服务对同屏正式版本的读数必须一致。"""
    h = login(client, "admin", "admin123")
    ids = ids_by_code(client, h, "scr_lobby_side", "pl_lift_loop", "win_workday")
    screen_id = ids["screen_id"]

    p1 = _publish(client, h, ids, "同源·第一次")
    p2 = _publish(client, h, ids, "同源·第二次")

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": screen_id, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200, ev.text
    eval_version = ev.json()["version"]

    history = _publication_history(client, h, screen_id)
    hist_version = history[0]["version"]

    assert eval_version == p2["version"] == hist_version, (
        f"三源版本不一致：求值={eval_version} 发布={p2['version']} 历史={hist_version}"
    )
    assert p2["version"] == p1["version"] + 1, "再次上屏未升版，同源对账失去基准"
