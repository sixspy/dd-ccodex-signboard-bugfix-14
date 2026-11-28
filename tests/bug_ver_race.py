"""红测丙（signboard-bugfix-14）：同屏升版互斥必须可复现。

争用口径：同账号两个独立会话同时对同一屏幕发起升版。
- 互斥正确时：仅一路成功（200），败方在锁处即被拒（409），禁止无锁双成；
- 胜方 version 恰好加一，正式区只落一条；
- 争用结束写锁零残留，败方随后可重试成功（争用核销，不塞取舍）；
- 甲路径直写与乙路径影子升正共用同一把同屏锁，不得各开旁门。

确定性复现手段（两道同步）：
1. 取锁屏障：包装 publish_svc.acquire，两路会话都抵达取锁点后才同时放行，
   强制在同一瞬间竞争同一把同屏锁，排除“调度让两路串行各成一次”的假互斥；
2. 临界区门闩：包装 publish_svc._load_refs（取锁成功之后），统计真正进入
   “已持锁、事务中”临界区的会话数。修复前互斥失效时两路同时进入（inside=2，
   双 200）；修复后仅一路进入（inside=1），另一路在锁管理器处吃 409。
"""
from __future__ import annotations

import threading

import pytest

import publish_svc
from conftest import ids_by_code, login
from db import connect
import duel_ver_bump_pack as pack


class CriticalGate:
    """放行前阻塞在已取锁临界区内，并记录进入临界区的会话数。"""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self.inside = 0
        self._open = False

    def wait_inside(self, expected: int, timeout: float = 4.0) -> int:
        with self._cond:
            self._cond.wait_for(lambda: self.inside >= expected, timeout=timeout)
            return self.inside

    def release_all(self) -> None:
        with self._cond:
            self._open = True
            self._cond.notify_all()

    def __call__(self, *args, **kwargs):
        with self._cond:
            self.inside += 1
            self._cond.notify_all()
            self._cond.wait_for(lambda: self._open, timeout=10.0)
        return _ORIG_REFS(*args, **kwargs)


_ORIG_REFS = publish_svc._load_refs
_ORIG_ACQUIRE = publish_svc.acquire


class _StartGate:
    """前两个到达者彼此同步后同时放行；之后的调用（如主线程重试）直接通过。"""

    def __init__(self, parties: int = 2) -> None:
        self._parties = parties
        self._cond = threading.Condition()
        self._arrived = 0
        self._open = False

    def wait(self, timeout: float = 10.0) -> None:
        with self._cond:
            if self._open:
                return
            self._arrived += 1
            if self._arrived >= self._parties:
                self._open = True
                self._cond.notify_all()
                return
            self._cond.wait_for(lambda: self._open, timeout=timeout)


@pytest.fixture()
def gate(monkeypatch):
    g = CriticalGate()
    monkeypatch.setattr(publish_svc, "_load_refs", g)

    # 取锁启动门：两路对决会话都到 acquire 门口才同时放，制造真实同屏锁竞争；
    # 对决结束后主线程的败方重试调用不再被门挡住。
    start = _StartGate(2)

    def _barriered_acquire(lock_key, holder, ttl_sec=20):
        start.wait(timeout=10)
        return _ORIG_ACQUIRE(lock_key, holder, ttl_sec)

    monkeypatch.setattr(publish_svc, "acquire", _barriered_acquire)
    return g


def _official_row(screen_id: int) -> dict | None:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM publications WHERE screen_id=? AND official=1 ORDER BY id",
            (screen_id,),
        ).fetchall()
    if not rows:
        return None
    assert len(rows) == 1, f"同屏正式区应仅一条，实际 {len(rows)} 条"
    return dict(rows[0])


def _lock_residue(screen_id: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM write_locks WHERE lock_key=?",
            (f"publish:{screen_id}",),
        ).fetchone()["c"]


def _assert_one_win_one_conflict(result) -> None:
    assert not result.errors, f"争用产生异常而非锁冲突：{result.errors}"
    assert sorted(result.statuses) == [200, 409], (
        f"同屏升版互斥失效，期望一成一败(200/409)，实际 {result.statuses}"
    )
    assert result.ok_count == 1 and result.conflict_count == 1
    assert any("锁" in (b.get("detail") or "") for b in result.losers), "败方必须是锁冲突，而非其他取舍"


def test_official_vs_official_mutex(client, gate):
    """争用测：两路甲路径同屏升版，必须一成一锁冲突，禁止无锁双成。"""
    h = login(client)
    ids = ids_by_code(client, h, "scr_lobby_main", "pl_lobby_day", "win_workday")
    screen_id = ids["screen_id"]
    start_version = _official_row(screen_id)["version"]

    result_holder = {}

    def _run():
        result_holder["r"] = pack.run_duel("official_vs_official", ids)

    th = threading.Thread(target=_run)
    th.start()

    # 互斥正确：只有一路能进入已取锁临界区；给足时间证明第二路被锁挡在外面
    entered = gate.wait_inside(1)
    assert entered == 1, f"互斥失效：{entered} 路同时进入同屏临界区（无锁双成）"
    gate.release_all()
    th.join(timeout=10)
    assert not th.is_alive(), "争用线程挂死，锁未释放"
    result = result_holder["r"]

    _assert_one_win_one_conflict(result)
    row = _official_row(screen_id)
    assert row["version"] == start_version + 1, "胜方必须恰好加一"
    assert _lock_residue(screen_id) == 0, "争用后写锁残留"

    # 败方重试：锁释放后可正常上屏并继续升版（争用核销勿塞取舍）
    again = client.post(
        "/api/publish/official",
        headers=h,
        json=pack.payload(ids, "争用·败方重试"),
    )
    assert again.status_code == 200, again.text
    assert again.json()["version"] == start_version + 2


def test_official_vs_shadow_promote_share_one_mutex(client, gate, monkeypatch):
    """甲路径直写与乙路径升正必须互斥，禁止任一旁门双成。"""
    h = login(client)
    # 选用带种子正式发布的屏幕，保证升版连续性可断言
    ids = ids_by_code(client, h, "scr_meet_d1", "pl_meet_guide", "win_weekend")
    screen_id = ids["screen_id"]

    # 备料影子也走 _load_refs，临时摘除临界区门闩，避免阻塞并污染 inside 计数
    monkeypatch.setattr(publish_svc, "_load_refs", _ORIG_REFS)
    shadow_id = pack.prepare_shadow(ids)
    monkeypatch.setattr(publish_svc, "_load_refs", gate)
    start_version = _official_row(screen_id)["version"]

    holder = {}

    def _run():
        holder["r"] = pack.run_duel("official_vs_promote", ids, shadow_id=shadow_id)

    th = threading.Thread(target=_run)
    th.start()

    entered = gate.wait_inside(1)
    assert entered == 1, f"甲乙两路绕过同屏锁同时进入临界区：{entered}"
    gate.release_all()
    th.join(timeout=10)
    assert not th.is_alive(), "争用线程挂死，锁未释放"
    result = holder["r"]

    _assert_one_win_one_conflict(result)
    row = _official_row(screen_id)
    assert row["version"] == start_version + 1

    with connect() as conn:
        shadow = conn.execute("SELECT status FROM publish_shadows WHERE id=?", (shadow_id,)).fetchone()
    if result.winners and result.winners[0].get("path") == "shadow_promote":
        assert shadow["status"] == "promoted"
    else:
        # 败方是升正：影子仍 open，重试后必须成功
        assert shadow["status"] == "open"
        retry = client.post(f"/api/publish/shadow/{shadow_id}/promote", headers=h, json={})
        assert retry.status_code == 200, retry.text
        assert retry.json()["version"] == start_version + 2
        with connect() as conn:
            shadow2 = conn.execute(
                "SELECT status FROM publish_shadows WHERE id=?", (shadow_id,)
            ).fetchone()
        assert shadow2["status"] == "promoted"

    assert _lock_residue(screen_id) == 0
