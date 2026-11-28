"""变更历史：发布留痕带版本快照，并对同屏版本连续性做对账（禁止假绿）。"""
from __future__ import annotations

from fastapi import APIRouter, Header

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/history", tags=["history"])

# 仅这些动作代表一次正式上屏，需要参与版本对账
PUBLISH_ACTIONS = ("publish_official", "promote_shadow")

# 同屏发布历史按时间正序对账：同屏首笔须为该屏最低版本，其后每笔须为前笔 + 1。
# aligned 在读取时由历史事实推导，未升版/断序一律 0，历史侧不自行刷绿。
_ALIGNED_EXPR = """
CASE
  WHEN h.entity_kind <> 'publication' OR h.action NOT IN ('publish_official','promote_shadow')
    OR h.screen_id = 0 OR h.version = 0 THEN 1
  WHEN NOT EXISTS (
    SELECT 1 FROM change_history hp
    WHERE hp.entity_kind = 'publication'
      AND hp.action IN ('publish_official','promote_shadow')
      AND hp.screen_id = h.screen_id AND hp.id < h.id
  ) THEN 1
  WHEN EXISTS (
    SELECT 1 FROM change_history hp
    WHERE hp.entity_kind = 'publication'
      AND hp.action IN ('publish_official','promote_shadow')
      AND hp.screen_id = h.screen_id AND hp.id < h.id
      AND hp.version = h.version - 1
  ) THEN 1
  ELSE 0
END
"""

_LIST_SQL = f"""
SELECT h.*, {_ALIGNED_EXPR} AS aligned
FROM change_history h
ORDER BY h.id DESC
LIMIT ?
"""

_COUNT_SQL = f"""
SELECT COUNT(*) c FROM change_history h
WHERE h.entity_kind = 'publication'
  AND h.action IN ('publish_official','promote_shadow')
  AND ({_ALIGNED_EXPR}) = 0
"""


def _reconcile(rows: list[dict]) -> list[dict]:
    for row in rows:
        row["aligned"] = bool(row.get("aligned"))
    return rows


@router.get("")
def list_history(limit: int = 100, authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(_LIST_SQL, (max(1, min(limit, 300)),)).fetchall()
        )
    return {"items": _reconcile(rows)}


def count_misaligned(conn) -> int:
    """供总览复用：未对齐（未升版/断序）的发布历史笔数，禁止跨服务安置成绿。"""
    return conn.execute(_COUNT_SQL).fetchone()["c"]
