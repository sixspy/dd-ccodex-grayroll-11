"""熔断后恢复：必须引用历史版本号回放规则（甲路径，当日封死）。

口径：
- 缺历史版本号 -> 整笔拒写，正式区零改，开关保持 killed。
- 带号 -> 内容一律取该版本快照；手填 kind/percent/cohort 全部忽略，只用于提示。
- 恢复写正式规则、版本快照、变更历史、发布记录同一事务联写；与历史回放共用「恢复写口互斥」。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel

from audit_svc import write_audit, write_history
from auth import current_user, require_writer
from db import connect
from locks import RESTORE_LOCK_KEY, acquire, release
from validators import require_int, require_str
from versioning import (
    SOURCE_KILL,
    SOURCE_RESTORE,
    alignment_for_rule,
    get_snapshot,
    latest_official_rule,
    replayable_versions,
    write_official_version,
)

router = APIRouter(prefix="/api/restore", tags=["restore"])

# 仅并发核对脚本/测试用的临界区加宽秒数，默认 0（不影响线上行为）。
CRITICAL_SECTION_DELAY = 0.0


class RestoreIn(BaseModel):
    flag_id: int
    env_id: int
    history_version: int | None = None
    # 以下为遗留手填字段：仅为兼容旧前端，接受但一律忽略。
    kind: str | None = None
    percent: int | None = None
    cohort_id: int | None = None
    note: str


@router.get("/candidates")
def candidates(authorization: str | None = Header(default=None)):
    """已熔断候选项：只列该开关确有熔断快照的环境，避免无规则环境凑数。"""
    current_user(authorization)
    with connect() as conn:
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT f.id AS flag_id, f.key, f.title, f.status, e.id AS env_id, e.code AS env_code,
                       r.percent AS last_percent, r.version AS last_version
                FROM flags f
                JOIN environments e
                JOIN flag_rules r ON r.flag_id=f.id AND r.env_id=e.id AND r.official=1
                WHERE f.status='killed'
                ORDER BY f.id, e.risk_level
                """
            ).fetchall()
        ]
        items = []
        for row in rows:
            row["replayable_versions"] = replayable_versions(
                conn, row["flag_id"], row["env_id"], row["last_version"]
            )
            items.append(row)
    return {"items": items}


@router.get("/history/{flag_id}/env/{env_id}")
def history_versions(flag_id: int, env_id: int, authorization: str | None = Header(default=None)):
    """恢复页可选历史版本：只列熔断前、非熔断快照的正式版本。"""
    current_user(authorization)
    fid = require_int(flag_id, "开关", 1)
    eid = require_int(env_id, "环境", 1)
    with connect() as conn:
        rule = latest_official_rule(conn, fid, eid)
        before = rule["version"] if rule else None
        versions = [
            v for v in replayable_versions(conn, fid, eid, before) if v["source"] != SOURCE_KILL
        ]
        current = dict(rule) if rule else None
    return {"flag_id": fid, "env_id": eid, "current": current, "versions": versions}


@router.post("")
def restore(body: RestoreIn, authorization: str | None = Header(default=None)):
    """从熔断恢复：按历史版本号回放；缺号或引熔断快照整笔拒写。"""
    user = current_user(authorization)
    require_writer(user)
    fid = require_int(body.flag_id, "开关", 1)
    eid = require_int(body.env_id, "环境", 1)
    note = require_str(body.note, "恢复说明", 4)
    if body.history_version is None:
        raise HTTPException(400, detail="恢复须引用历史版本号；手填比例不予采纳，正式区零改")
    ref_ver = require_int(body.history_version, "历史版本号", 1)
    session_id = user["session_id"]
    with connect() as conn:
        acquire(conn, RESTORE_LOCK_KEY, user["username"], session_id)
        try:
            fl = conn.execute("SELECT * FROM flags WHERE id=?", (fid,)).fetchone()
            if not fl:
                raise HTTPException(404, detail="开关不存在")
            if fl["status"] != "killed":
                raise HTTPException(400, detail="仅已熔断开关可走恢复")
            if not conn.execute("SELECT 1 FROM environments WHERE id=?", (eid,)).fetchone():
                raise HTTPException(404, detail="环境不存在")
            if CRITICAL_SECTION_DELAY:
                time.sleep(CRITICAL_SECTION_DELAY)
            current = latest_official_rule(conn, fid, eid)
            snap = get_snapshot(conn, fid, eid, ref_ver)
            if snap is None:
                raise HTTPException(400, detail=f"历史版本号 {ref_ver} 不存在；整笔拒写，正式区零改")
            if snap["source"] == SOURCE_KILL:
                raise HTTPException(400, detail=f"历史版本号 {ref_ver} 是熔断快照，不可回放；整笔拒写")
            if current is not None and ref_ver >= current["version"]:
                raise HTTPException(
                    400, detail=f"历史版本号 {ref_ver} 不早于当前熔断版本，须引用熔断前版本"
                )

            ver, fp = write_official_version(
                conn,
                flag_id=fid,
                env_id=eid,
                kind=snap["kind"],
                percent=int(snap["percent"]),
                cohort_id=snap["cohort_id"],
                source=SOURCE_RESTORE,
                actor=user["username"],
                restored_from_version=ref_ver,
                session_id=session_id,
            )
            conn.execute("UPDATE flags SET status='active' WHERE id=?", (fid,))
            now = time.time()
            released = conn.execute(
                "INSERT INTO releases(flag_id, env_id, version, summary, status, official, published_at, published_by) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (fid, eid, ver, f"恢复：{note}", "published", 1, now, user["username"]),
            )
            rid = released.lastrowid
            write_audit(
                conn,
                user["username"],
                "restore",
                "release",
                rid,
                f"history_version={ref_ver} fingerprint={fp}",
            )
            write_history(
                conn,
                user["username"],
                "restore_replay",
                f"回放历史 v{ref_ver} -> 正式 v{ver}；{note}",
                flag_id=fid,
                env_id=eid,
            )
            conn.commit()
            return {
                "release_id": rid,
                "version": ver,
                "restored_from_version": ref_ver,
                "kind": snap["kind"],
                "percent": int(snap["percent"]),
                "cohort_id": snap["cohort_id"],
                "snapshot_fingerprint": fp,
                "status": "active",
            }
        finally:
            release(conn, RESTORE_LOCK_KEY, user["username"], session_id)
            conn.commit()


@router.get("/alignment/{flag_id}/env/{env_id}")
def restore_alignment(flag_id: int, env_id: int, authorization: str | None = Header(default=None)):
    """恢复页口径：当前正式规则是否由历史版本回放而来。"""
    current_user(authorization)
    fid = require_int(flag_id, "开关", 1)
    eid = require_int(env_id, "环境", 1)
    with connect() as conn:
        rule = latest_official_rule(conn, fid, eid)
        result = alignment_for_rule(conn, fid, eid, rule)
    return result
