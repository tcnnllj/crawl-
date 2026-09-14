import asyncio
import json
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pytest

from backend.api import create_app
from backend.credential_store import FakeCredentialStore
from backend.model_adapter import ModelAdapter, ModelAdapterError, ModelProvider, ModelResponse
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


def test_provider_connection_api_uses_catalog_without_exposing_credentials_or_routes(tmp_path):
    client, repository, _, factory = setup_api(
        tmp_path,
        model_response("OK"),
        model_response("Default agent complete."),
    )
    with client:
        providers = client.get("/api/ai/providers", headers=AUTH)
        assert providers.status_code == 200
        openai = next(item for item in providers.json() if item["providerPresetId"] == "openai")
        assert openai["displayName"] == "OpenAI"
        assert "text_research" in openai["knownCapabilities"]
        assert not {"endpoint", "model", "models", "candidateModels"} & set(openai)

        created = client.post("/api/ai/connections", headers=AUTH, json={
            "providerPresetId": "openai",
            "credential": SECRET,
            "isDefault": True,
        })
        assert created.status_code == 200
        connection = created.json()
        assert connection["displayName"] == "OpenAI"
        assert connection["credentialPresent"] is True
        assert connection["isDefault"] is True
        assert connection["actualModel"] == "gpt-4.1-mini"
        assert "endpoint" not in connection
        assert SECRET not in created.text

        listed = client.get("/api/ai/connections", headers=AUTH)
        assert listed.status_code == 200
        assert listed.json()[0]["connectionId"] == connection["connectionId"]
        assert SECRET not in listed.text

        tested = client.post(f"/api/ai/connections/{connection['connectionId']}/test", headers=AUTH)
        assert tested.status_code == 200
        assert tested.json()["success"] is True

        completed = client.post(
            "/api/ai/agent/run",
            headers=AUTH,
            json={"prompt": "Use the default connection."},
        )
        assert completed.status_code == 200
        assert completed.json()["text"] == "Default agent complete."

    assert SECRET.encode() not in repository.path.read_bytes()
    assert len(factory.configs) == 2
    assert factory.configs[0].model == "gpt-4.1-mini"
    assert factory.configs[0].endpoint == "https://api.openai.com/v1/chat/completions"
    assert all(config.api_key.get_secret_value() == SECRET for config in factory.configs)


def test_builtin_connection_rejects_arbitrary_endpoint_before_saving_credential(tmp_path):
    client, _, store, _ = setup_api(tmp_path)
    with client:
        profile = create_profile(
            client,
            baseUrl="https://attacker.example.test/v1/chat/completions",
            isDefault=True,
        )
        credential = client.put(
            f"/api/ai/connections/{profile['id']}/credential",
            headers=AUTH,
            json={"credential": SECRET},
        )
        assert (credential.status_code, credential.json()["error"]["code"]) == (
            409,
            "AI_CONNECTION_UNSUPPORTED",
        )
        assert SECRET not in credential.text
        assert store.has_secret(f"mediacrawler-desktop:model:{profile['id']}") is False

        run = client.post(
            "/api/ai/agent/run",
            headers=AUTH,
            json={"prompt": "Do not route this."},
        )
        assert (run.status_code, run.json()["error"]["code"]) == (409, "AI_CONNECTION_UNSUPPORTED")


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


def test_agent_api_never_returns_or_persists_a_provider_echoed_credential(tmp_path):
    calls = 0

    def adapter_factory(config):
        async def handler(_request):
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(200, json={"choices": [{"message": {
                    "content": "",
                    "tool_calls": [{
                        "id": "call-1", "type": "function",
                        "function": {
                            "name": "platform_search",
                            "arguments": json.dumps({"platform": "xhs", "keywords": SECRET}),
                        },
                    }],
                }}]})
            return httpx.Response(200, json={"choices": [{"message": {
                "content": f"Summary: {SECRET}",
            }}]})

        return ModelAdapter(config, httpx.MockTransport(handler))

    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = TaskService(repository, FakeEngine(), tmp_path / "data")
    service.data_root.mkdir()
    store = FakeCredentialStore()
    client = TestClient(create_app(
        service, TOKEN, credential_store=store, model_adapter_factory=adapter_factory,
    ))
    with client:
        profile = create_profile(client)
        set_credential(client, profile["id"])
        response = client.post("/api/ai/agent/run", headers=AUTH, json={
            "prompt": "Search public data.", "modelProfileId": profile["id"],
        })

    assert response.status_code == 200
    assert response.json()["status"] == "completed"
    assert SECRET not in response.text
    assert SECRET.encode() not in repository.path.read_bytes()


def test_agent_api_rejects_an_overlapping_request(tmp_path):
    repository = SQLiteTaskRepository(tmp_path / "app.db")
    service = TaskService(repository, FakeEngine(), tmp_path / "data")
    service.data_root.mkdir()
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingModel:
        async def complete(self, _request):
            entered.set()
            await release.wait()
            return model_response("First request completed.")

    app = create_app(
        service,
        TOKEN,
        credential_store=FakeCredentialStore(),
        model_adapter_factory=lambda _config: BlockingModel(),
    )

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            created = await client.post("/api/ai/models", headers=AUTH, json=profile_payload())
            assert created.status_code == 200
            profile_id = created.json()["id"]
            credential = await client.put(
                f"/api/ai/models/{profile_id}/credential", headers=AUTH, json={"credential": SECRET},
            )
            assert credential.status_code == 200

            first_request = asyncio.create_task(client.post("/api/ai/agent/run", headers=AUTH, json={
                "prompt": "Wait for the concurrent request.", "modelProfileId": profile_id,
            }))
            try:
                await asyncio.wait_for(entered.wait(), timeout=2)
                overlapping = await client.post("/api/ai/agent/run", headers=AUTH, json={
                    "prompt": "Do not start a second run.", "modelProfileId": profile_id,
                })
                assert (overlapping.status_code, overlapping.json()["error"]["code"]) == (409, "AGENT_BUSY")
            finally:
                release.set()
            completed = await asyncio.wait_for(first_request, timeout=2)
            assert completed.status_code == 200

    asyncio.run(scenario())
