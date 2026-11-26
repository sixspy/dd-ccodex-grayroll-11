"""红测·争用：双会话同时恢复同一开关，锁键「恢复写口互斥」必须互斥。

失败测争用：两路抢「恢复写口互斥」无锁双成（本文件应红）。
双会话败方零正式改；争用核销落在 contention_marks。
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app import app
from db import connect

ENV_PROD = 3
RESTORE_LOCK_KEY = "恢复写口互斥"


def _h(client) -> dict:
    t = client.post("/api/login", json={"username": "admin", "password": "admin123"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def _mk_killed(client, h) -> int:
    key = f"restore.race.{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/flags",
        headers=h,
        json={"key": key, "title": "恢复争用开关", "description": "红测夹具", "owner": "admin"},
    )
    assert r.status_code == 200, r.text
    fid = r.json()["id"]
    r = client.post(
        "/api/releases/publish",
        headers=h,
        json={
            "flag_id": fid,
            "env_id": ENV_PROD,
            "kind": "percent",
            "percent": 17,
            "summary": "争用红测前置发布",
            "use_shadow": False,
        },
    )
    assert r.status_code == 200, r.text
    r = client.post(
        "/api/kill",
        headers=h,
        json={"flag_id": fid, "env_id": ENV_PROD, "reason": "争用红测前置熔断"},
    )
    assert r.status_code == 200, r.text
    return fid


def test_dual_session_restore_is_mutexed_and_loser_writes_nothing(monkeypatch):
    import time

    import restore_svc

    real_write = restore_svc.write_official_version

    def slow_write(*a, **kw):
        # 故意在持锁临界区内拉宽时间窗，让双会话必然相撞；不改变业务结果。
        time.sleep(0.4)
        return real_write(*a, **kw)

    monkeypatch.setattr(restore_svc, "write_official_version", slow_write)

    with TestClient(app) as c1, TestClient(app) as c2:
        h1 = _h(c1)
        h2 = _h(c2)  # 第二个会话：同一账号、不同 token
        fid = _mk_killed(c1, h1)

        barrier = threading.Barrier(2)

        def hit(client, headers, note):
            barrier.wait(timeout=15)
            r = client.post(
                "/api/restore",
                headers=headers,
                json={"flag_id": fid, "env_id": ENV_PROD, "history_version": 1, "note": note},
            )
            return r.status_code, r.text

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(hit, c1, h1, "会话甲回放恢复")
            f2 = pool.submit(hit, c2, h2, "会话乙回放恢复")
            res1, res2 = f1.result(), f2.result()

        codes = sorted([res1[0], res2[0]])
        assert codes == [200, 409], f"双会话未互斥：{res1} / {res2}"

        with connect() as conn:
            rule = conn.execute(
                "SELECT * FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1",
                (fid, ENV_PROD),
            ).fetchone()
            # 前置发布 v1 + 熔断 v2 -> 胜方只许再写一版 v3
            assert rule["version"] == 3, "败方仍改正式版本（双成）"
            assert rule["percent"] == 17
            assert rule["restored_from_version"] == 1

            rel = conn.execute(
                "SELECT COUNT(*) c FROM releases WHERE flag_id=? AND env_id=? AND version=3",
                (fid, ENV_PROD),
            ).fetchone()["c"]
            assert rel == 1, "恢复发布记录被写了两笔"

            hist = conn.execute(
                "SELECT COUNT(*) c FROM change_history "
                "WHERE flag_id=? AND env_id=? AND action='restore_replay'",
                (fid, ENV_PROD),
            ).fetchone()["c"]
            assert hist == 1, "恢复/历史回放被写了两笔"

            marks = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM contention_marks WHERE lock_key=?", (RESTORE_LOCK_KEY,)
                ).fetchall()
            ]
        assert len(marks) == 1, "争用未核销到锁键「恢复写口互斥」"
        assert marks[0]["loser"] and marks[0]["winner"]
        assert marks[0]["loser"] != marks[0]["winner"], "锁持有者未按会话区分"
