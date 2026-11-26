"""duel_restore_hist_ver：恢复 vs 历史回放并发双请求核对脚本。

用途：验证锁键「恢复写口互斥」在双会话下真互斥，败方零正式改、
争用核销落 contention_marks、恢复后求值与快照同源。

用法：
  .venv/bin/python scripts/duel_restore_hist_ver.py            # 进程内 TestClient
  .venv/bin/python scripts/duel_restore_hist_ver.py --base-url http://127.0.0.1:11821
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

ENV_PROD = 3
RESTORE_LOCK_KEY = "恢复写口互斥"


def _db_path() -> Path:
    return ROOT / "data" / "app.db"


def _dump(flag_id: int) -> dict:
    conn = sqlite3.connect(_db_path())
    conn.row_factory = sqlite3.Row
    try:
        rule = conn.execute(
            "SELECT * FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1",
            (flag_id, ENV_PROD),
        ).fetchone()
        snap = None
        if rule is not None and rule["restored_from_version"] is not None:
            snap = conn.execute(
                "SELECT * FROM rule_versions WHERE flag_id=? AND env_id=? AND version=?",
                (flag_id, ENV_PROD, rule["restored_from_version"]),
            ).fetchone()
        marks = conn.execute(
            "SELECT * FROM contention_marks WHERE lock_key=? ORDER BY id", (RESTORE_LOCK_KEY,)
        ).fetchall()
        rel = conn.execute(
            "SELECT COUNT(*) c FROM releases WHERE flag_id=? AND env_id=?", (flag_id, ENV_PROD)
        ).fetchone()["c"]
        hist = conn.execute(
            "SELECT COUNT(*) c FROM change_history WHERE flag_id=? AND env_id=? AND action='restore_replay'",
            (flag_id, ENV_PROD),
        ).fetchone()["c"]
        return {
            "rule": dict(rule) if rule else None,
            "snapshot": dict(snap) if snap else None,
            "contention": [dict(m) for m in marks],
            "release_count": rel,
            "restore_history_count": hist,
        }
    finally:
        conn.close()


def _setup(client, headers) -> tuple[int, str]:
    key = f"duel.restore.{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/flags",
        headers=headers,
        json={"key": key, "title": "并发恢复核验开关", "description": "duel 脚本夹具", "owner": "admin"},
    )
    r.raise_for_status()
    fid = r.json()["id"]
    r = client.post(
        "/api/releases/publish",
        headers=headers,
        json={
            "flag_id": fid,
            "env_id": ENV_PROD,
            "kind": "percent",
            "percent": 17,
            "summary": "并发核验前置发布",
            "use_shadow": False,
        },
    )
    r.raise_for_status()
    if r.json()["version"] != 1:
        raise SystemExit(f"前置发布版本异常：{r.json()}")
    r = client.post(
        "/api/kill",
        headers=headers,
        json={"flag_id": fid, "env_id": ENV_PROD, "reason": "并发核验前置熔断"},
    )
    r.raise_for_status()
    return fid, key


def run_inproc() -> int:
    from fastapi.testclient import TestClient

    import restore_svc

    from app import app
    from db import init_db

    # 拉宽持锁临界区，使双会话必然相撞；不改变业务结果。
    restore_svc.CRITICAL_SECTION_DELAY = 0.4
    init_db()
    with TestClient(app) as c1, TestClient(app) as c2:
        h1 = {"Authorization": f"Bearer {c1.post('/api/login', json={'username': 'admin', 'password': 'admin123'}).json()['token']}"}
        h2 = {"Authorization": f"Bearer {c2.post('/api/login', json={'username': 'admin', 'password': 'admin123'}).json()['token']}"}
        fid, key = _setup(c1, h1)
        barrier = threading.Barrier(2)

        def hit(c, h, note):
            barrier.wait(timeout=15)
            r = c.post(
                "/api/restore",
                headers=h,
                json={"flag_id": fid, "env_id": ENV_PROD, "history_version": 1, "note": note},
            )
            return r.status_code, r.text

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(hit, c1, h1, "duel 会话甲按历史恢复")
            f2 = pool.submit(hit, c2, h2, "duel 会话乙按历史恢复")
            res = [f1.result(), f2.result()]
        ev = c1.post(
            "/api/evaluate",
            headers=h1,
            json={"flag_key": key, "env_code": "prod", "subject_key": "u-1001"},
        ).json()
    return _report(fid, res, ev)


def run_http(base_url: str) -> int:
    """外部服务模式：确定性验证互斥两段。

    第一段（锁被占）——两路同时冲「恢复写口互斥」，双双 409，正式区零改；
    第二段（锁释放）——放开锁后一路恢复成功，按历史版本回放、与快照同源。
    """
    import httpx

    c1 = httpx.Client(base_url=base_url, timeout=20)
    c2 = httpx.Client(base_url=base_url, timeout=20)
    h1 = {"Authorization": f"Bearer {c1.post('/api/login', json={'username': 'admin', 'password': 'admin123'}).json()['token']}"}
    h2 = {"Authorization": f"Bearer {c2.post('/api/login', json={'username': 'admin', 'password': 'admin123'}).json()['token']}"}
    fid, key = _setup(c1, h1)

    def lock_conn():
        conn = sqlite3.connect(_db_path())
        conn.row_factory = sqlite3.Row
        return conn

    with lock_conn() as conn:
        conn.execute(
            "INSERT INTO row_locks(lock_key, holder, expires_at) VALUES(?,?,?) "
            "ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder, expires_at=excluded.expires_at",
            (RESTORE_LOCK_KEY, "pre-holder", 9e18),
        )
        conn.commit()

    barrier = threading.Barrier(2)

    def hit(c, h, note):
        barrier.wait(timeout=15)
        r = c.post(
            "/api/restore",
            headers=h,
            json={"flag_id": fid, "env_id": ENV_PROD, "history_version": 1, "note": note},
        )
        return r.status_code, r.text

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(hit, c1, h1, "duel 会话甲按历史恢复")
        f2 = pool.submit(hit, c2, h2, "duel 会话乙按历史恢复")
        contended = [f1.result(), f2.result()]

    with lock_conn() as conn:
        rule_during = conn.execute(
            "SELECT * FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1", (fid, ENV_PROD)
        ).fetchone()
        conn.execute("DELETE FROM row_locks WHERE lock_key=?", (RESTORE_LOCK_KEY,))
        conn.commit()
    during = dict(rule_during) if rule_during else None

    ok_ct = c1.post(
        "/api/restore",
        headers=h1,
        json={"flag_id": fid, "env_id": ENV_PROD, "history_version": 1, "note": "duel 释放后恢复"},
    )
    success = (ok_ct.status_code, ok_ct.text)
    ev = c1.post(
        "/api/evaluate",
        headers=h1,
        json={"flag_key": key, "env_code": "prod", "subject_key": "u-1001"},
    ).json()
    c1.close()
    c2.close()
    dump = _dump(fid)
    print("== duel_restore_hist_ver (http) ==")
    print("撞锁响应：", [{"status": s, "body": b} for s, b in contended])
    print("锁占用期间正式规则：", {"version": during["version"], "percent": during["percent"]} if during else None)
    print("释放后恢复：", {"status": success[0], "body": success[1]})
    print("争用痕：", dump["contention"])
    print("求值：", {k: ev.get(k) for k in ("percent", "version", "restored_from_version", "snapshot_match")})
    checks = {
        "撞锁两路都 409": sorted(r[0] for r in contended) == [409, 409],
        "撞锁期间正式零改(仍 v2/0%)": bool(during) and during["version"] == 2 and during["percent"] == 0,
        "争用核销落锁键(2 条)": len(dump["contention"]) == 2,
        "释放后单路恢复成功 v3": success[0] == 200 and dump["rule"]["version"] == 3,
        "引用历史版本v1": dump["rule"]["restored_from_version"] == 1,
        "恢复发布只一笔": dump["release_count"] == 2,
        "历史回放只一笔": dump["restore_history_count"] == 1,
        "求值与快照同源": ev.get("snapshot_match") is True,
        "求值比例=快照17%": ev.get("percent") == 17,
    }
    ok = True
    for name, passed in checks.items():
        print(("  [PASS] " if passed else "  [FAIL] ") + name)
        ok = ok and passed
    print("结论：", "通过" if ok else "失败")
    return 0 if ok else 1
    return _report(fid, res, ev)


def _report(flag_id: int, responses: list, ev: dict) -> int:
    dump = _dump(flag_id)
    rule = dump["rule"]
    codes = sorted(r[0] for r in responses)
    checks = {
        "双会话互斥(200+409)": codes == [200, 409],
        "正式版本只进一版(v3)": bool(rule) and rule["version"] == 3,
        "引用历史版本v1": bool(rule) and rule["restored_from_version"] == 1,
        "恢复发布只一笔": dump["release_count"] == 2,  # 前置发布 + 恢复
        "历史回放只一笔": dump["restore_history_count"] == 1,
        "争用核销落锁键": len(dump["contention"]) == 1,
        "求值与快照同源": ev.get("snapshot_match") is True
        and ev.get("rule_fingerprint") == (dump["snapshot"] or {}).get("fingerprint"),
        "求值比例=快照17%": ev.get("percent") == 17,
    }
    print("== duel_restore_hist_ver ==")
    print("响应：", [{"status": s, "body": b} for s, b in responses])
    print("正式规则：", rule)
    print("争用痕：", dump["contention"])
    print("求值：", {k: ev.get(k) for k in ("percent", "version", "restored_from_version", "snapshot_match")})
    ok = True
    for name, passed in checks.items():
        print(("  [PASS] " if passed else "  [FAIL] ") + name)
        ok = ok and passed
    print("结论：", "通过" if ok else "失败")
    return 0 if ok else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="")
    args = ap.parse_args()
    if args.base_url:
        return run_http(args.base_url)
    return run_inproc()


if __name__ == "__main__":
    raise SystemExit(main())
