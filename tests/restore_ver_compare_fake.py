"""红测·对比假绿：未升正/无历史版本号的手填恢复不得被对比当成历史对齐。

失败测乙：对比把未升正手填恢复当成历史对齐假绿（本文件应红）。
该红属对比服务，不能靠恢复服务单点校验蒙混过关。
"""
from __future__ import annotations

import time
import uuid

from fastapi.testclient import TestClient

from app import app
from db import connect

ENV_PROD = 3


def _h(client) -> dict:
    t = client.post("/api/login", json={"username": "admin", "password": "admin123"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def _mk_flag(client, h) -> tuple[int, str]:
    key = f"restore.cmp.{uuid.uuid4().hex[:8]}"
    r = client.post(
        "/api/flags",
        headers=h,
        json={"key": key, "title": "对比假绿开关", "description": "红测夹具", "owner": "admin"},
    )
    assert r.status_code == 200, r.text
    return r.json()["id"], key


def test_unversioned_hand_typed_restore_is_not_history_aligned():
    """正式规则内容恰好与历史快照相同，但没有历史版本引用 -> 不得判历史对齐。"""
    with TestClient(app) as client:
        h = _h(client)
        fid, _key = _mk_flag(client, h)

        # 历史正式发布：v1 = 20%
        r = client.post(
            "/api/releases/publish",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": ENV_PROD,
                "kind": "percent",
                "percent": 20,
                "summary": "对比假绿前置发布",
                "use_shadow": False,
            },
        )
        assert r.status_code == 200, r.text

        # 未升正的影子草案：与历史同比例
        r = client.post(
            "/api/releases/publish",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": ENV_PROD,
                "kind": "percent",
                "percent": 20,
                "summary": "未升正黑影草案",
                "use_shadow": True,
            },
        )
        assert r.status_code == 200, r.text

        # 模拟遗留数据：手填恢复直接写正式 v2，内容与 v1 快照一模一样，但没有历史版本引用
        with connect() as conn:
            conn.execute(
                "DELETE FROM flag_rules WHERE flag_id=? AND env_id=? AND official=1",
                (fid, ENV_PROD),
            )
            conn.execute(
                "INSERT INTO flag_rules(flag_id, env_id, kind, percent, cohort_id, version, official, updated_at) "
                "VALUES(?,?,?,?,?,?,1,?)",
                (fid, ENV_PROD, "percent", 20, None, 2, time.time()),
            )
            conn.commit()

        detail = client.get(f"/api/compare/flag/{fid}/env/{ENV_PROD}", headers=h)
        assert detail.status_code == 200, detail.text
        body = detail.json()
        assert "history_alignment" in body, "对比服务未给出历史对齐口径，默认假绿"
        ha = body["history_alignment"]
        assert ha["aligned"] is False, "无历史版本号的手填恢复被判历史对齐"
        assert ha["history_version"] is None
        assert ha["source"] != "history"
        assert ha["rule_fingerprint"]
        assert ha["snapshot_fingerprint"] is None
        # 未升正草案只能算 pending，不能算对齐
        assert body["has_pending_shadow"] is True


def test_kill_snapshot_is_never_history_alignment():
    """熔断快照（0%）即使版本号存在，也不得被当成可回放的历史对齐。"""
    with TestClient(app) as client:
        h = _h(client)
        fid, _key = _mk_flag(client, h)
        r = client.post(
            "/api/releases/publish",
            headers=h,
            json={
                "flag_id": fid,
                "env_id": ENV_PROD,
                "kind": "percent",
                "percent": 30,
                "summary": "熔断快照假绿前置",
                "use_shadow": False,
            },
        )
        assert r.status_code == 200, r.text
        r = client.post(
            "/api/kill",
            headers=h,
            json={"flag_id": fid, "env_id": ENV_PROD, "reason": "熔断快照假绿检查"},
        )
        assert r.status_code == 200, r.text

        with connect() as conn:
            conn.execute(
                "UPDATE flag_rules SET restored_from_version=2 "
                "WHERE flag_id=? AND env_id=? AND official=1",
                (fid, ENV_PROD),
            )
            conn.commit()

        detail = client.get(f"/api/compare/flag/{fid}/env/{ENV_PROD}", headers=h)
        assert detail.status_code == 200, detail.text
        ha = detail.json()["history_alignment"]
        assert ha["aligned"] is False, "熔断快照被判历史对齐"
        assert ha["history_version"] == 2
        assert ha["source"] in ("kill_snapshot", "fingerprint_mismatch")
