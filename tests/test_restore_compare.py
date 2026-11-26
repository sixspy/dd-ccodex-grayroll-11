from fastapi.testclient import TestClient
from app import app


def _h(client):
    t = client.post("/api/login", json={"username": "admin", "password": "admin123"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_compare_matrix():
    with TestClient(app) as client:
        h = _h(client)
        r = client.get("/api/compare/matrix", headers=h)
        assert r.status_code == 200
        body = r.json()
        assert len(body["envs"]) == 3
        assert len(body["matrix"]) >= 5


def test_schedule_list():
    with TestClient(app) as client:
        h = _h(client)
        r = client.get("/api/schedules", headers=h)
        assert r.status_code == 200
        assert len(r.json()["items"]) >= 1


def test_restore_killed_flag():
    with TestClient(app) as client:
        h = _h(client)
        # 旧口径（手填比例、不带历史版本号）必须整笔拒写
        r = client.post(
            "/api/restore",
            headers=h,
            json={"flag_id": 4, "env_id": 3, "kind": "percent", "percent": 5, "note": "小流量恢复验证"},
        )
        assert r.status_code == 400, r.text

        # 甲路径：先造一版可回放历史（发布 12% -> 熔断），再按历史版本号恢复
        r = client.post(
            "/api/releases/publish",
            headers=h,
            json={
                "flag_id": 5,
                "env_id": 3,
                "kind": "percent",
                "percent": 12,
                "summary": "恢复前置发布",
                "use_shadow": False,
            },
        )
        assert r.status_code == 200, r.text
        hist_ver = r.json()["version"]
        r = client.post(
            "/api/kill",
            headers=h,
            json={"flag_id": 5, "env_id": 3, "reason": "恢复前置熔断"},
        )
        assert r.status_code == 200, r.text

        r = client.post(
            "/api/restore",
            headers=h,
            json={"flag_id": 5, "env_id": 3, "history_version": hist_ver, "note": "小流量恢复验证"},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] == "active"
        assert body["restored_from_version"] == hist_ver
        assert body["percent"] == 12
