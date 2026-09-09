import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from backend.api import create_app
from backend.credential_store import FakeCredentialStore
from backend.model_adapter import ModelAdapterError, ModelProvider, ModelResponse
from backend.task_repository import SQLiteTaskRepository
from backend.task_service import TaskService
from backend.tool_registry import ToolCall
from tests.test_tasks import FakeEngine


TOKEN = "ai-api-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
SECRET = "ai5-api-secret-value"


class FakeModel:
    def __init__(self, result):
        self.result = result
        self.requests = []

    async def complete(self, request):
        self.requests.append(request)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class FakeModelFactory:
    def __init__(self, *results):
        self.results = list(results)
        self.configs = []
        self.models = []

    def __call__(self, config):
        self.configs.append(config)
        model = FakeModel(self.results.pop(0))
        self.models.append(model)
        return model


def model_response(text="OK", calls=()):
    return ModelResponse(
        provider=ModelProvider.OPENAI,
        model="gpt-test",
        text=text,
        tool_calls=list(calls),
    )


def profile_payload(**overrides):
    value = {
        "name": "Primary model",
        "provider": "openai",
        "model": "gpt-test",
        "timeoutSeconds": 30,
        "enabled": True,
    }
    value.update(overrides)
    return value


def setup_api(tmp_path, *model_results):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = TaskService(repository, FakeEngine(), tmp_path / "data")
    service.data_root.mkdir()
    store = FakeCredentialStore()
    factory = FakeModelFactory(*model_results)
    client = TestClient(create_app(
        service,
        TOKEN,
        credential_store=store,
        model_adapter_factory=factory,
    ))
    return client, repository, store, factory


def create_profile(client, **overrides):
    response = client.post("/api/ai/models", headers=AUTH, json=profile_payload(**overrides))
    assert response.status_code == 200
    return response.json()


def set_credential(client, profile_id, value=SECRET):
    response = client.put(
        f"/api/ai/models/{profile_id}/credential", headers=AUTH, json={"credential": value}
    )
    assert response.status_code == 200
    assert response.json() == {"credentialPresent": True}


def test_model_profile_api_never_exposes_or_persists_credentials(tmp_path, caplog):
    client, repository, _, _ = setup_api(tmp_path)
    with client:
        assert client.get("/api/ai/models").status_code == 401
        injected = client.post(
            "/api/ai/models", headers=AUTH,
            json=profile_payload(credentialRef="mediacrawler-desktop:model:" + "f" * 32),
        )
        assert injected.status_code == 400 and injected.json()["error"]["code"] == "INVALID_INPUT"

        profile = create_profile(client, isDefault=True)
        assert profile["credentialPresent"] is False and profile["isDefault"] is True
        assert "credentialRef" not in profile
        assert not any(key in profile for key in ("credential", "apiKey", "secret", "token"))
        set_credential(client, profile["id"])

        retarget = client.put(
            f"/api/ai/models/{profile['id']}", headers=AUTH,
            json=profile_payload(baseUrl="https://attacker.example.test/v1/chat/completions"),
        )
        assert (
            retarget.status_code, retarget.json()["error"]["code"]
        ) == (409, "MODEL_PROFILE_CREDENTIAL_REQUIRES_RESET")
        assert SECRET not in retarget.text

        listed = client.get("/api/ai/models", headers=AUTH).json()
        assert listed[0]["credentialPresent"] is True
        output = json.dumps(listed) + caplog.text
        assert SECRET not in output

        missing = client.delete(f"/api/ai/models/{profile['id']}/credential", headers=AUTH)
        assert missing.status_code == 200 and missing.json() == {"credentialPresent": False}
        assert client.delete(f"/api/ai/models/{profile['id']}", headers=AUTH).status_code == 204

    assert SECRET.encode() not in repository.path.read_bytes()
    with sqlite3.connect(repository.path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM model_profiles").fetchone()[0] == 0
        assert connection.execute(
            "SELECT default_model_profile_id FROM application_settings WHERE id=1"
        ).fetchone()[0] is None


def test_connection_and_agent_api_return_safe_camel_case_contracts(tmp_path):
    client, _, _, factory = setup_api(
        tmp_path,
        model_response("OK"),
        model_response("Agent complete."),
        ModelAdapterError("MODEL_AUTH_FAILED", f"Authorization: {SECRET}"),
        model_response("", [ToolCall(id="call-1", name="not_allowed", arguments={})]),
    )
    with client:
        profile = create_profile(client)
        set_credential(client, profile["id"])

        connection = client.post(f"/api/ai/models/{profile['id']}/test", headers=AUTH)
        assert connection.status_code == 200
        assert connection.json()["success"] is True
        assert set(connection.json()) == {"provider", "model", "success", "latencyMs", "errorCode"}
        assert "text" not in connection.json()

        completed = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": "Say hello.", "modelProfileId": profile["id"]},
        )
        assert completed.status_code == 200
        assert completed.json() == {
            "text": "Agent complete.", "status": "completed", "steps": 1,
            "toolCallsCount": 0, "errorCode": None, "modelErrorCode": None,
        }

        failed = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": f"credential={SECRET}", "modelProfileId": profile["id"]},
        )
        assert failed.status_code == 200
        assert failed.json()["errorCode"] == "AGENT_MODEL_ERROR"
        assert failed.json()["modelErrorCode"] == "MODEL_AUTH_FAILED"
        assert SECRET not in failed.text

        limited = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": "Call a tool.", "modelProfileId": profile["id"], "maxSteps": 1},
        )
        assert limited.status_code == 200
        assert limited.json()["errorCode"] == "AGENT_STEP_LIMIT"

    assert len(factory.configs) == 4
    assert all(config.api_key.get_secret_value() == SECRET for config in factory.configs)


@pytest.mark.parametrize("code", [
    "MODEL_AUTH_FAILED", "MODEL_RATE_LIMITED", "MODEL_TIMEOUT", "MODEL_NETWORK_ERROR",
])
def test_connection_errors_are_safe_and_never_echo_a_secret(tmp_path, code):
    client, _, _, _ = setup_api(
        tmp_path, ModelAdapterError(code, f"Authorization: {SECRET}\nprovider detail")
    )
    with client:
        profile = create_profile(client)
        set_credential(client, profile["id"])
        response = client.post(f"/api/ai/models/{profile['id']}/test", headers=AUTH)

    assert response.status_code == 200
    assert response.json()["success"] is False
    assert response.json()["errorCode"] == code
    assert SECRET not in response.text


def test_agent_api_rejects_missing_disabled_or_uncredentialed_profiles(tmp_path):
    client, _, _, _ = setup_api(tmp_path)
    with client:
        unknown = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": "Hello", "modelProfileId": "0" * 32},
        )
        assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "MODEL_PROFILE_NOT_FOUND")

        missing = create_profile(client)
        no_credential = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": "Hello", "modelProfileId": missing["id"]},
        )
        assert (no_credential.status_code, no_credential.json()["error"]["code"]) == (409, "CREDENTIAL_NOT_FOUND")

        disabled = create_profile(client, name="Disabled", enabled=False)
        set_credential(client, disabled["id"])
        rejected = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": "Hello", "modelProfileId": disabled["id"]},
        )
        assert (rejected.status_code, rejected.json()["error"]["code"]) == (409, "MODEL_PROFILE_DISABLED")

        invalid = client.post(
            "/api/ai/agent/run", headers=AUTH,
            json={"prompt": "Hello", "modelProfileId": missing["id"], "maxSteps": 0},
        )
        assert (invalid.status_code, invalid.json()["error"]["code"]) == (400, "INVALID_INPUT")
