"""红测·甲路径：恢复必须引用历史版本号回放规则；缺号整笔拒写、正式零增。

复现夹具：手填比例且未带历史版本号的恢复请求。
失败测甲：无版本号仍写入正式恢复规则（本文件应红）。
"""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app import app
from db import connect

ENV_PROD = 3


def _h(client) -> dict:
    t = client.post("/api/login", json={"username": "admin", "password": "admin123"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def _mk_killed(client, h) -> tuple[int, str]:
    """登记 -> 正式发布 17% -> 官方熔断 0%。返回开关 id 与 key。"""
    key = f"restore.req.{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/flags",
        headers=h,
        json={"key": key, "title": "恢复红测开关", "description": "红测夹具", "owner": "admin"},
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
            "summary": "恢复红测前置发布",
            "use_shadow": False,
        },
    )
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 1
    r = client.post(
        "/api/kill",
        headers=h,
        json={"flag_id": fid, "env_id": ENV_PROD, "reason": "恢复红测前置紧急熔断"},
    )
    assert r.status_code == 200, r.text
    return fid, key


def _official(fid: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1",
            (fid, ENV_PROD),
        ).fetchone()
    return dict(row) if row else None


def _restore_rows(fid: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM change_history "
            "WHERE flag_id=? AND env_id=? AND action IN ('restore','restore_replay')",
            (fid, ENV_PROD),
        ).fetchone()["c"]


def _release_rows(fid: int) -> int:
    with connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM releases WHERE flag_id=? AND env_id=?",
            (fid, ENV_PROD),
        ).fetchone()["c"]


def test_restore_without_history_version_is_rejected_and_keeps_official_zero():
    """甲路径：缺历史版本号 -> 整笔拒写，正式规则版本/内容零增。"""
    with TestClient(app) as client:
        h = _h(client)
        fid, _key = _mk_killed(client, h)
        before = _official(fid)
        assert before is not None and before["percent"] == 0 and before["version"] == 2

        # 夹具：手填 77%，且不带任何历史版本号
        r = client.post(
            "/api/restore",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": ENV_PROD,
                "kind": "percent",
                "percent": 77,
                "note": "手填比例且未带历史版本号",
            },
        )
        assert r.status_code == 400, r.text
        assert "历史版本" in r.text

        after = _official(fid)
        assert after is not None
        assert after["percent"] == 0, "缺号仍改动正式比例"
        assert after["version"] == before["version"], "缺号仍升正式版本"
        with connect() as conn:
            status = conn.execute("SELECT status FROM flags WHERE id=?", (fid,)).fetchone()["status"]
        assert status == "killed", "缺号仍把开关置回 active"
        assert _restore_rows(fid) == 0
        assert _release_rows(fid) == 1  # 只有前置发布，没有恢复发布


def test_missing_history_version_number_is_rejected():
    """引用不存在的历史版本号同样整笔拒写。"""
    with TestClient(app) as client:
        h = _h(client)
        fid, _key = _mk_killed(client, h)
        before = _official(fid)
        r = client.post(
            "/api/restore",
            headers=h,
            json={"flag_id": fid, "env_id": ENV_PROD, "history_version": 999, "note": "引用不存在历史号"},
        )
        assert r.status_code == 400, r.text
        after = _official(fid)
        assert after["version"] == before["version"]
        assert after["percent"] == 0
        assert _restore_rows(fid) == 0


def test_hand_typed_percent_is_not_honored_version_replay_wins():
    """带历史版本号时，比例/类型/人群必须来自该版本快照，手填字段一律忽略。"""
    with TestClient(app) as client:
        h = _h(client)
        fid, key = _mk_killed(client, h)

        r = client.post(
            "/api/restore",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": ENV_PROD,
                "history_version": 1,
                "kind": "cohort",  # 手填类型，必须被忽略
                "percent": 99,  # 手填比例，必须被忽略
                "cohort_id": 2,
                "note": "回放历史版本一号",
            },
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "active"
        assert body["restored_from_version"] == 1
        assert body["version"] == 3  # 熔断版 2 -> 恢复版 3
        assert body["percent"] == 17, "手填 99% 被采纳"
        assert body["kind"] == "percent"

        rule = _official(fid)
        assert rule["percent"] == 17
        assert rule["kind"] == "percent"
        assert rule["restored_from_version"] == 1

        # 恢复后求值必须与历史快照同源
        ev = client.post(
            "/api/evaluate",
            headers=h,
            json={"flag_key": key, "env_code": "prod", "subject_key": "u-1001"},
        )
        assert ev.status_code == 200, ev.text
        evb = ev.json()
        assert evb["percent"] == 17, "求值比例与快照不一致"
        assert evb.get("restored_from_version") == 1
        assert evb.get("snapshot_match") is True
        assert evb.get("rule_fingerprint") == body["snapshot_fingerprint"]

        # 恢复与历史回放同事务联写：版本快照 + 变更历史 + 发布记录同时存在
        with connect() as conn:
            snap = conn.execute(
                "SELECT * FROM rule_versions WHERE flag_id=? AND env_id=? AND version=3",
                (fid, ENV_PROD),
            ).fetchone()
            hist = conn.execute(
                "SELECT COUNT(*) c FROM change_history "
                "WHERE flag_id=? AND env_id=? AND action='restore_replay'",
                (fid, ENV_PROD),
            ).fetchone()["c"]
            rel = conn.execute(
                "SELECT COUNT(*) c FROM releases WHERE flag_id=? AND env_id=? AND version=3",
                (fid, ENV_PROD),
            ).fetchone()["c"]
        assert snap is not None and snap["restored_from_version"] == 1
        assert snap["fingerprint"] == body["snapshot_fingerprint"]
        assert hist == 1
        assert rel == 1


def test_kill_snapshot_version_is_not_a_replay_source():
    """必须引用熔断前版本；引用熔断快照（0%）不得恢复。"""
    with TestClient(app) as client:
        h = _h(client)
        fid, _key = _mk_killed(client, h)
        before = _official(fid)
        assert before["version"] == 2  # 熔断快照
        r = client.post(
            "/api/restore",
            headers=h,
            json={"flag_id": fid, "env_id": ENV_PROD, "history_version": 2, "note": "误引熔断快照"},
        )
        assert r.status_code == 400, r.text
        after = _official(fid)
        assert after["version"] == 2
        assert after["percent"] == 0
        assert _restore_rows(fid) == 0
