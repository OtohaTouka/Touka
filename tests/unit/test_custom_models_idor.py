import pytest
from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.routers.custom_models import user_service
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity


@pytest.fixture
def test_users():
    """在測試沙箱的 users.json 中建立一位管理員（A）與一位一般使用者（B）。"""
    auth_service = AuthService()
    
    # 清空沙箱中既有的使用者以確保環境乾淨
    def _clear(users):
        users.clear()
    auth_service._atomic_users_write(_clear)
    
    user_a = auth_service.create_user(
        email="owner_a@touka.io",
        password="password123",
        role="admin"
    )
    user_b = auth_service.create_user(
        email="owner_b@touka.io",
        password="password123",
        role="normal"
    )
    return user_a, user_b


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def test_custom_model_idor_lifecycle(client, test_users, monkeypatch):
    """TDD Test: Verify IDOR privilege boundaries and dynamic owned_agents updating.

    建立的人是管理員 A。碰不到這個模型的有三種：一般使用者 B、B 切成的靈魂（這兩種在設定閘門
    就擋，ADR-0377），以及管理員代打成的靈魂（過得了閘門，由擁有權檢查擋）。
    """
    user_a, user_b = test_users
    auth_service = AuthService()
    
    # 使用 monkeypatch 安全修改屬性以避免全域污染
    monkeypatch.setattr(user_service.auth_service, "users_file_path", auth_service.users_file_path)
    
    # 1. 以 A 身分登入/建立模型
    identity_a = AgentIdentity.for_role(agent_id=user_a.id, role="admin", is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: identity_a
    
    model_id = "test-model-a"
    
    # 建立自定義模型 model-a
    resp = client.post(f"/ui/custom_models/{model_id}", json={
        "name": "Model A",
        "description": "A's model",
        "systemPrompt": "You are A's assistant.",
        "config": {"base_model": "gemini-2.5-flash"}
    })
    if resp.status_code != 200:
        pytest.fail(f"CREATE FAILED: {resp.status_code} - {resp.text}")
    
    # 驗證 model-a 自動註冊至 A 的 owned_agents 清單中 (SSOT)
    db_user_a = auth_service.get_user_by_id(user_a.id)
    assert model_id in db_user_a.owned_agents
    
    # 2. 換成別人，嘗試平行越權
    others = {
        "user": AgentIdentity.for_role(agent_id=user_b.id, role="normal", is_human=True),
        "soul": AgentIdentity.for_role(agent_id="IdorSoulB", role="Owner"),
        "admin-as-a-soul": AgentIdentity(agent_id="IdorSoulB", human_role="admin"),
    }
    for name, other in others.items():
        app.dependency_overrides[get_verified_identity] = lambda who=other: who
        url = f"/ui/custom_models/{model_id}"
        hacked = {"name": "Hacked Model", "systemPrompt": "You are hacked.", "config": {}}
        # 2.1 讀取、2.2 修改、2.3 重命名、2.4 刪除
        refused = (
            client.get(url),
            client.post(url, json=hacked),
            client.post(f"{url}/rename", json={"new_id": "hacked-model-new"}),
            client.delete(url),
        )
        for resp in refused:
            assert resp.status_code == 403, (name, resp.request.method, resp.text)
            assert "AUTH_PERMISSION_DENIED" in resp.text

        # 2.5 列出模型：過得了閘門的看到的是空的 (不應枚舉出他人模型)
        resp_list = client.get("/ui/custom_models")
        if name == "admin-as-a-soul":
            assert resp_list.status_code == 200
            assert not any(m["id"] == model_id for m in resp_list.json()["models"])
        else:
            assert resp_list.status_code == 403

    # 3. 切換回 A 身分，執行合法變更
    app.dependency_overrides[get_verified_identity] = lambda: identity_a
    
    # 3.1 驗證 A 可以在清單中看見自己的模型
    resp_list_a = client.get("/ui/custom_models")
    models_list_a = resp_list_a.json().get("models", [])
    assert any(m["id"] == model_id for m in models_list_a)
    
    # 3.2 重新命名模型
    new_model_id = "test-model-a-renamed"
    resp_rename_a = client.post(f"/ui/custom_models/{model_id}/rename", json={
        "new_id": new_model_id
    })
    assert resp_rename_a.status_code == 200
    
    # 驗證 owned_agents 同步更新，舊的移除，新的加入
    db_user_a_updated = auth_service.get_user_by_id(user_a.id)
    assert model_id not in db_user_a_updated.owned_agents
    assert new_model_id in db_user_a_updated.owned_agents
    
    # 3.3 刪除模型
    resp_delete_a = client.delete(f"/ui/custom_models/{new_model_id}")
    assert resp_delete_a.status_code == 200
    
    # 驗證 owned_agents 中的模型已被清除
    db_user_a_final = auth_service.get_user_by_id(user_a.id)
    assert new_model_id not in db_user_a_final.owned_agents
    
    app.dependency_overrides.clear()
