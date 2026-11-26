"""规则版本快照：正式规则的每一版都留指纹，恢复只许按版本号回放。

正确性口径（甲路径，当日封死）：
- 恢复必须引用历史版本号；缺号整笔拒写，正式区零改。
- 恢复写入的规则内容、变更历史、版本快照、发布记录同一事务落库。
- 熔断快照（percent=0 的紧急关闭版）不得作为回放来源。
"""
from __future__ import annotations

import hashlib
import time

SOURCE_PUBLISH = "publish"
SOURCE_PUBLISH_PROMOTE = "publish_promote"
SOURCE_RULE_PROMOTE = "rule_promote"
SOURCE_KILL = "kill"
SOURCE_SCHEDULE = "schedule"
SOURCE_RESTORE = "restore_replay"
SOURCE_SEED = "seed_publish"
KILL_SOURCES = (SOURCE_KILL,)


def content_fingerprint(flag_id: int, env_id: int, kind: str, percent: int, cohort_id: int | None) -> str:
    """规则内容指纹：同一 (开关, 环境, 类型, 比例, 人群) 恒等，不含版本号。"""
    payload = f"{flag_id}|{env_id}|{kind}|{percent}|{'-' if cohort_id is None else cohort_id}"
    return hashlib.sha256(payload.encode()).hexdigest()


def latest_official_rule(conn, flag_id: int, env_id: int):
    return conn.execute(
        "SELECT * FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1", (flag_id, env_id)
    ).fetchone()


def get_snapshot(conn, flag_id: int, env_id: int, version: int):
    return conn.execute(
        "SELECT * FROM rule_versions WHERE flag_id=? AND env_id=? AND version=?",
        (flag_id, env_id, version),
    ).fetchone()


def record_version(
    conn,
    *,
    flag_id: int,
    env_id: int,
    version: int,
    kind: str,
    percent: int,
    cohort_id: int | None,
    source: str,
    actor: str,
    restored_from_version: int | None = None,
    session_id: str | None = None,
    created_at: float | None = None,
) -> str:
    """在正式规则落库的同一事务里记版本快照，返回内容指纹。"""
    fp = content_fingerprint(flag_id, env_id, kind, percent, cohort_id)
    existing = get_snapshot(conn, flag_id, env_id, version)
    if existing:
        raise ValueError(f"规则版本已存在：flag={flag_id} env={env_id} v{version}")
    conn.execute(
        "INSERT INTO rule_versions(flag_id, env_id, version, kind, percent, cohort_id, fingerprint, "
        "source, restored_from_version, created_at, created_by, session_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            flag_id,
            env_id,
            version,
            kind,
            percent,
            cohort_id,
            fp,
            source,
            restored_from_version,
            time.time() if created_at is None else created_at,
            actor,
            session_id,
        ),
    )
    return fp


def write_official_version(
    conn,
    *,
    flag_id: int,
    env_id: int,
    kind: str,
    percent: int,
    cohort_id: int | None,
    source: str,
    actor: str,
    restored_from_version: int | None = None,
    session_id: str | None = None,
) -> tuple[int, str]:
    """原子替换正式规则并留版本快照：返回 (新版本号, 指纹)。供发布/熔断/升正/调度/恢复复用。"""
    old = latest_official_rule(conn, flag_id, env_id)
    ver = (old["version"] + 1) if old else 1
    if old:
        conn.execute("DELETE FROM flag_rules WHERE id=?", (old["id"],))
    fp = content_fingerprint(flag_id, env_id, kind, percent, cohort_id)
    conn.execute(
        "INSERT INTO flag_rules(flag_id, env_id, kind, percent, cohort_id, version, official, "
        "fingerprint, restored_from_version, updated_at) VALUES(?,?,?,?,?,?,1,?,?,?)",
        (flag_id, env_id, kind, percent, cohort_id, ver, fp, restored_from_version, time.time()),
    )
    record_version(
        conn,
        flag_id=flag_id,
        env_id=env_id,
        version=ver,
        kind=kind,
        percent=percent,
        cohort_id=cohort_id,
        source=source,
        actor=actor,
        restored_from_version=restored_from_version,
        session_id=session_id,
    )
    return ver, fp


def replayable_versions(conn, flag_id: int, env_id: int, before_version: int | None = None) -> list[dict]:
    """可用于回放的历史快照：排除熔断快照，严格早于当前（熔断）版本。"""
    sql = (
        "SELECT version, kind, percent, cohort_id, fingerprint, source, created_at "
        "FROM rule_versions WHERE flag_id=? AND env_id=? AND source NOT IN ('kill')"
    )
    args: list = [flag_id, env_id]
    if before_version is not None:
        sql += " AND version < ?"
        args.append(before_version)
    sql += " ORDER BY version DESC"
    return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def alignment_for_rule(conn, flag_id: int, env_id: int, rule) -> dict:
    """对比页口径：只有「正式规则由某历史版本回放而来且指纹吻合」才算历史对齐。"""
    if rule is None:
        return {
            "aligned": False,
            "history_version": None,
            "source": "no_official_rule",
            "rule_fingerprint": None,
            "snapshot_fingerprint": None,
        }
    rule_fp = rule["fingerprint"] or content_fingerprint(
        flag_id, env_id, rule["kind"], rule["percent"], rule["cohort_id"]
    )
    ref = rule["restored_from_version"]
    if ref is None:
        return {
            "aligned": False,
            "history_version": None,
            "source": "unreferenced_hand_typed",
            "rule_fingerprint": rule_fp,
            "snapshot_fingerprint": None,
        }
    snap = get_snapshot(conn, flag_id, env_id, ref)
    if snap is None:
        return {
            "aligned": False,
            "history_version": ref,
            "source": "missing_snapshot",
            "rule_fingerprint": rule_fp,
            "snapshot_fingerprint": None,
        }
    if snap["source"] in KILL_SOURCES:
        return {
            "aligned": False,
            "history_version": ref,
            "source": "kill_snapshot",
            "rule_fingerprint": rule_fp,
            "snapshot_fingerprint": snap["fingerprint"],
        }
    if snap["fingerprint"] != rule_fp:
        return {
            "aligned": False,
            "history_version": ref,
            "source": "fingerprint_mismatch",
            "rule_fingerprint": rule_fp,
            "snapshot_fingerprint": snap["fingerprint"],
        }
    return {
        "aligned": True,
        "history_version": ref,
        "source": "history",
        "rule_fingerprint": rule_fp,
        "snapshot_fingerprint": snap["fingerprint"],
    }
