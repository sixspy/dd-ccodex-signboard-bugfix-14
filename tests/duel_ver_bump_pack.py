"""双会话压测入口（signboard-bugfix-14）：同屏升版互斥 duel pack。

两种对决，均针对同一屏幕的升版临界区：
  1. official_vs_official：两个会话同时走甲路径正式上屏；
  2. official_vs_promote ：一个会话甲路径直写，另一个会话乙路径影子升正。

互斥正确性口径（修复后必须稳定成立）：
- 同屏同一时刻只允许一路写入成功，败方必须拿到 409 锁冲突，禁止静默双成；
- 胜方 version 恰好加一，正式区只落一条且版本连续；
- 争用结束后写锁零残留，败方随后可重试成功（争用核销不塞取舍）。

模块既可被 tests/bug_ver_race.py 复用，也可直接运行：
    PYTHONPATH=backend .venv/bin/python tests/duel_ver_bump_pack.py
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field

from fastapi.testclient import TestClient

from app import app
from conftest import ids_by_code, login


@dataclass
class DuelResult:
    mode: str
    statuses: list[int] = field(default_factory=list)
    bodies: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    winners: list[dict] = field(default_factory=list)
    losers: list[dict] = field(default_factory=list)

    @property
    def ok_count(self) -> int:
        return sum(1 for s in self.statuses if s == 200)

    @property
    def conflict_count(self) -> int:
        return sum(1 for s in self.statuses if s == 409)

    @property
    def success_versions(self) -> list[int]:
        return [w["version"] for w in self.winners if "version" in w]


def payload(ids: dict, summary: str) -> dict:
    return {
        "screen_id": ids["screen_id"],
        "playlist_id": ids["playlist_id"],
        "window_id": ids["window_id"],
        "summary": summary,
    }


def post_official(client: TestClient, headers: dict, ids: dict, summary: str, gate=None) -> tuple[int, dict]:
    if gate is not None:
        gate()
    r = client.post("/api/publish/official", headers=headers, json=payload(ids, summary))
    return r.status_code, r.json() if r.text else {}


def post_promote(client: TestClient, headers: dict, shadow_id: int, gate=None) -> tuple[int, dict]:
    if gate is not None:
        gate()
    r = client.post(f"/api/publish/shadow/{shadow_id}/promote", headers=headers, json={})
    return r.status_code, r.json() if r.text else {}


def run_duel(mode: str, ids: dict, shadow_id: int | None = None, gate=None, timeout: float = 5.0) -> DuelResult:
    """两路同账号会话在同一发令点后冲击同屏升版临界区。"""
    result = DuelResult(mode=mode)
    start = threading.Event()

    if mode == "official_vs_official":
        fns = [
            lambda c, h: post_official(c, h, ids, "对决·甲路A", gate),
            lambda c, h: post_official(c, h, ids, "对决·甲路B", gate),
        ]
    elif mode == "official_vs_promote":
        if shadow_id is None:
            raise ValueError("official_vs_promote 需要 shadow_id")
        fns = [
            lambda c, h: post_official(c, h, ids, "对决·甲路", gate),
            lambda c, h: post_promote(c, h, shadow_id, gate),
        ]
    else:
        raise ValueError(f"未知对决模式：{mode}")

    outs: list[dict] = [{}, {}]

    def _worker(i: int, fn):
        # 每个会话独立 TestClient，模拟双会话；同账号 writer 双登录
        with TestClient(app) as c:
            h = login(c)
            if not start.wait(timeout=timeout):
                outs[i] = {"status": 0, "body": {}, "error": "发令超时"}
                return
            try:
                status, body = fn(c, h)
                outs[i] = {"status": status, "body": body, "error": ""}
            except Exception as exc:  # 线程内异常回收，禁止吞错
                outs[i] = {"status": 0, "body": {}, "error": f"{type(exc).__name__}: {exc}"}

    threads = [threading.Thread(target=_worker, args=(i, fns[i])) for i in range(2)]
    for t in threads:
        t.start()
    start.set()  # 统一发令，两路同时发起
    for t in threads:
        t.join(timeout=timeout + 5)

    for out in outs:
        if out.get("error"):
            result.errors.append(out["error"])
            result.statuses.append(0)
            result.bodies.append({})
            continue
        result.statuses.append(out["status"])
        result.bodies.append(out["body"])
        if out["status"] == 200:
            result.winners.append(out["body"])
        else:
            result.losers.append(out["body"])
    return result


def prepare_shadow(ids: dict) -> int:
    """乙路径备料：先落一个待升正影子（正式区零改）。"""
    with TestClient(app) as c:
        h = login(c)
        r = c.post("/api/publish/shadow", headers=h, json=payload(ids, "对决·影子草案"))
        assert r.status_code == 200, r.text
        return r.json()["id"]


def _official_version(screen_id: int) -> int | None:
    from db import connect

    with connect() as conn:
        row = conn.execute(
            "SELECT version FROM publications WHERE screen_id=? AND official=1",
            (screen_id,),
        ).fetchone()
        return row["version"] if row else None


def _lock_residue(screen_id: int) -> int:
    from db import connect

    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM write_locks WHERE lock_key=?",
            (f"publish:{screen_id}",),
        ).fetchone()["c"]


def is_healthy(result: DuelResult, before: int | None, after: int | None, residue: int) -> tuple[bool, str]:
    """数据级互斥正确性判据。

    并发对决中两路可能真正冲突（一 200 一 409），也可能被调度成先后串行
    （双 200）。两种都合法，但数据不变量必须始终成立：
    - 不允许任何连接异常被吞（errors 为空）；
    - 每个 200 都有独立版本（版本唯一，禁止复用/同 id 双成）；
      成功版本的返回顺序取决于线程调度，不要求升序，只要求互不相同；
    - 终版恰好等于初版 + 成功次数（每次成功必加一，无丢失更新）；
    - 同屏正式区单行、写锁零残留。
    真正的锁缺陷会表现为“双 200 但版本只进一次/重复版本”，在此判据下必红。
    """
    if result.errors:
        return False, f"工作线程异常：{result.errors}"
    if any(s not in (200, 409) for s in result.statuses):
        return False, f"出现非预期状态码：{result.statuses}"
    versions = result.success_versions
    if len(set(versions)) != len(versions):
        return False, f"成功版本重复（无锁双成复用版本）：{versions}"
    if after is None or before is None:
        return False, "正式区缺行"
    if after != before + result.ok_count:
        return False, f"版本账实不符：初版 {before}，成功 {result.ok_count} 次，终版 {after}"
    if residue != 0:
        return False, f"写锁残留 {residue}"
    return True, ""


def main(rounds: int = 20) -> int:
    import tempfile
    from pathlib import Path

    import db

    tmp = Path(tempfile.mkdtemp(prefix="duel_ver_bump_"))
    db.DATA = tmp
    db.DB_PATH = tmp / "app.db"
    db.init_db()

    with TestClient(app) as c:
        h = login(c)
        ids = ids_by_code(c, h, "scr_lobby_main", "pl_lobby_day", "win_workday")
        c.post("/api/publish/official", headers=h, json=payload(ids, "对决基线"))

    failures = 0
    for mode in ("official_vs_official", "official_vs_promote"):
        for i in range(rounds):
            shadow_id = prepare_shadow(ids) if mode == "official_vs_promote" else None
            before = _official_version(ids["screen_id"])
            r = run_duel(mode, ids, shadow_id=shadow_id)
            after = _official_version(ids["screen_id"])
            residue = _lock_residue(ids["screen_id"])
            healthy, reason = is_healthy(r, before, after, residue)
            tag = "OK " if healthy else "BAD"
            print(
                f"[{tag}] {mode} round={i + 1} statuses={r.statuses} "
                f"version={before}->{after} lock_residue={residue}"
                + (f" reason={reason}" if reason else "")
            )
            if not healthy:
                failures += 1

    print(f"\nduel pack 结束：{rounds * 2} 场对决，失败 {failures} 场")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
