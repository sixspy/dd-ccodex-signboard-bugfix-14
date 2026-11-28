"""写入短锁，防并发双写。

BUGFIX-14：旧实现仅靠 SQLite「SELECT 再 UPSERT」判锁，属于非原子的
检查-执行（TOCTOU），且对同 holder 放行重入。同账号双会话并发时两路可
同时读到“无锁”并各自写入，出现无锁双成、版本静默复用。

现以进程内每键守卫把“检查-置位”串行化为原子操作：同一 lock_key 任一时刻
仅登记一个未过期持有者，与 holder 身份无关；守卫只在取/放锁瞬间持有并立即
释放，互斥状态由 _holders 承担。write_locks 表降级为锁台账，仅作可观测
与 TTL 兜底。
"""
from __future__ import annotations

import threading
import time
from fastapi import APIRouter, Header, HTTPException

from auth import current_user, require_writer
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])


class _LockManager:
    """进程内同屏写互斥权威：每键守卫保证取/放锁的检查-置位原子化。"""

    def __init__(self) -> None:
        self._guards: dict[str, threading.Lock] = {}
        self._holders: dict[str, tuple[str, float]] = {}
        self._meta = threading.Lock()

    def _guard_for(self, lock_key: str) -> threading.Lock:
        with self._meta:
            guard = self._guards.get(lock_key)
            if guard is None:
                guard = threading.Lock()
                self._guards[lock_key] = guard
            return guard

    def acquire(self, lock_key: str, holder: str, ttl_sec: int) -> None:
        guard = self._guard_for(lock_key)
        with guard:  # 仅在检查-置位期间持守卫，结束即释放，杜绝 TOCTOU 双成
            now = time.time()
            current = self._holders.get(lock_key)
            if current and current[1] > now:
                raise HTTPException(409, f"资源锁定中：{current[0]}")
            expires_at = now + ttl_sec
            self._holders[lock_key] = (holder, expires_at)
            self._persist(lock_key, holder, expires_at)

    def release(self, lock_key: str, holder: str) -> None:
        guard = self._guard_for(lock_key)
        with guard:
            now = time.time()
            current = self._holders.get(lock_key)
            # 仅持锁者可释放；已过期被接管的锁不得由旧持有者误删
            if current and (current[0] == holder or current[1] <= now):
                self._holders.pop(lock_key, None)
                self._delete(lock_key)

    @staticmethod
    def _persist(lock_key: str, holder: str, expires_at: float) -> None:
        with connect() as conn:
            conn.execute(
                "INSERT INTO write_locks(lock_key,holder,expires_at) VALUES(?,?,?) "
                "ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder, expires_at=excluded.expires_at",
                (lock_key, holder, expires_at),
            )
            conn.commit()

    @staticmethod
    def _delete(lock_key: str) -> None:
        with connect() as conn:
            conn.execute("DELETE FROM write_locks WHERE lock_key=?", (lock_key,))
            conn.commit()


MANAGER = _LockManager()


def acquire(lock_key: str, holder: str, ttl_sec: int = 20) -> None:
    MANAGER.acquire(lock_key, holder, ttl_sec)


def release(lock_key: str, holder: str) -> None:
    MANAGER.release(lock_key, holder)


@router.post("/acquire")
def api_acquire(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    key = (body.get("lock_key") or "").strip()
    if not key:
        raise HTTPException(400, "缺少 lock_key")
    acquire(key, user["username"], int(body.get("ttl_sec") or 20))
    return {"ok": True, "lock_key": key, "holder": user["username"]}


@router.post("/release")
def api_release(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    key = (body.get("lock_key") or "").strip()
    release(key, user["username"])
    return {"ok": True}
