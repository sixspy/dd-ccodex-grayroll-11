"""行锁与争用痕（嵌进发布/熔断/恢复主写路径）。

锁以「会话」为持有单位：同一账号双会话也必须互斥，败方零正式改。
取锁走单条 UPSERT（SQLite 原子语句），不做先 select 再 insert 的窗口。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Header, HTTPException

from auth import current_user
from db import connect

router = APIRouter(prefix="/api/locks", tags=["locks"])
TTL = 20.0

# 恢复写口锁键：恢复与历史回放共用的单一互斥点，名字即契约。
RESTORE_LOCK_KEY = "恢复写口互斥"


class LockBusy(Exception):
    def __init__(self, key: str, winner: str) -> None:
        super().__init__(key)
        self.key = key
        self.winner = winner


def acquire_session(conn, key: str, holder: str, session_id: str) -> None:
    """原子取锁；被占则记争用痕并抛 LockBusy。同一会话可重入。

    取锁记录立即提交：主业务事务尚未提交时，其他连接也必须能看见这把锁，
    否则「先取锁再在同一事务里干活」等于没锁。
    """
    now = time.time()
    cur = conn.execute(
        "INSERT INTO row_locks(lock_key, holder, expires_at) VALUES(?,?,?) "
        "ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder, expires_at=excluded.expires_at "
        "WHERE row_locks.expires_at <= ? OR row_locks.holder = excluded.holder",
        (key, session_id, now + TTL, now),
    )
    if cur.rowcount == 0:
        row = conn.execute("SELECT * FROM row_locks WHERE lock_key=?", (key,)).fetchone()
        conn.execute(
            "INSERT INTO contention_marks(lock_key, loser, winner, loser_session, winner_session, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (key, session_id, row["holder"], session_id, row["holder"], now),
        )
        conn.commit()
        raise LockBusy(key, row["holder"])
    conn.commit()


def acquire(conn, key: str, holder: str, session_id: str | None = None) -> None:
    try:
        acquire_session(conn, key, holder, session_id or holder)
    except LockBusy as e:
        raise HTTPException(409, detail="发布锁争用，请稍后重试") from e


def release(conn, key: str, holder: str, session_id: str | None = None) -> None:
    conn.execute(
        "DELETE FROM row_locks WHERE lock_key=? AND holder=?",
        (key, session_id or holder),
    )


@router.get("/contention")
def list_contention(authorization: str | None = Header(default=None), limit: int = 40):
    current_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM contention_marks ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return {"items": [dict(r) for r in rows]}
