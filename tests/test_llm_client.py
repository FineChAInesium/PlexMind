import asyncio
import json
import os
from contextlib import contextmanager
from unittest.mock import patch

import httpx
import pytest

from app import llama_lifecycle, llm_client

PEG_ERROR = {"error": {"code": 500, "type": "server_error",
                       "message": "The model produced output that does not match the expected peg-native format"}}
REPLY = {"choices": [{"message": {"content": '[{"title": "Heat", "year": 1995}]'}}]}


@contextmanager
def llama(*responses):
    """Serve the given (status, body) pairs in order and record each payload."""
    payloads, queue = [], list(responses)

    def handler(request):
        payloads.append(json.loads(request.content))
        status, body = queue.pop(0)
        return httpx.Response(status, json=body)

    real_async = httpx.AsyncClient
    with patch.object(llama_lifecycle, "ON_DEMAND", False), \
            patch.object(llm_client.httpx, "AsyncClient",
                         lambda **kw: real_async(transport=httpx.MockTransport(handler), **kw)):
        yield payloads


def test_requests_disable_qwen_thinking():
    with llama((200, REPLY)) as payloads:
        assert asyncio.run(llm_client.generate_json("pick")) == [{"title": "Heat", "year": 1995}]
    assert payloads[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert payloads[0]["temperature"] == 0.2
    assert "seed" not in payloads[0]


def test_peg_native_500_is_resampled_not_raised():
    with llama((500, PEG_ERROR), (200, REPLY)) as payloads:
        assert asyncio.run(llm_client.generate_json("pick")) == [{"title": "Heat", "year": 1995}]
    assert len(payloads) == 2
    assert payloads[1]["seed"] == 2
    assert payloads[1]["temperature"] == 0.3


def test_repeated_peg_native_500s_end_as_a_parse_failure():
    with llama(*[(500, PEG_ERROR)] * (llm_client.MAX_RETRIES + 1)) as payloads:
        with pytest.raises(ValueError, match="did not return valid JSON") as caught:
            asyncio.run(llm_client.generate_json("pick"))
    assert len(payloads) == llm_client.MAX_RETRIES + 1
    assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)


@pytest.mark.parametrize("status, body", [
    (500, {"error": {"code": 500, "message": "boom"}}),
    (503, {"error": {"code": 503, "message": "Loading model"}}),
    (500, ["not", "an", "object"]),
])
def test_other_http_errors_are_raised_without_retrying(status, body):
    with llama((status, body)) as payloads:
        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(llm_client.generate_json("pick"))
    assert len(payloads) == 1


@contextmanager
def cloud(*responses, url="https://api.example.com/v1", model="cloud-model"):
    """Like llama(), but with a cloud API set; records (url, headers, payload).
    A response that is an exception is raised instead of answered."""
    seen, queue = [], list(responses)

    def handler(request):
        seen.append((str(request.url), request.headers, json.loads(request.content) if request.content else None))
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return httpx.Response(status, json=body)

    real_async = httpx.AsyncClient
    with patch.object(llama_lifecycle, "ON_DEMAND", False), \
            patch.object(llm_client, "CLOUD", True), \
            patch.object(llm_client, "LLM_API_KEY", "sk-test"), \
            patch.object(llm_client, "LLM_API_URL", url), \
            patch.object(llm_client, "LLM_MODEL", model), \
            patch.object(llm_client, "_CLOUD_DEFAULT_SAMPLING", False), \
            patch.dict(llm_client._CLOUD_CHECK, {"until": 0.0, "problem": None}), \
            patch.object(llm_client.httpx, "AsyncClient",
                         lambda **kw: real_async(transport=httpx.MockTransport(handler), **kw)):
        yield seen


def test_cloud_sends_key_and_no_llama_only_fields():
    with cloud((200, REPLY)) as seen:
        assert asyncio.run(llm_client.generate_json("pick")) == [{"title": "Heat", "year": 1995}]
    url, headers, payload = seen[0]
    assert url == "https://api.example.com/v1/chat/completions"
    assert headers["authorization"] == "Bearer sk-test"
    assert "chat_template_kwargs" not in payload
    assert payload["max_tokens"] == llm_client.MAX_TOKENS
    assert not payload["messages"][-1]["content"].startswith("/no_think")
    # Some providers refuse top_p next to a temperature, so only one is sent.
    assert payload["temperature"] == 0.2 and "top_p" not in payload


def test_openai_gets_max_completion_tokens():
    with cloud((200, REPLY), url="https://api.openai.com/v1") as seen:
        asyncio.run(llm_client.generate_json("pick"))
    assert seen[0][2]["max_completion_tokens"] == llm_client.MAX_TOKENS and "max_tokens" not in seen[0][2]


def test_cloud_asks_for_its_own_model_and_leaves_the_llama_choice_alone(tmp_path):
    # The dashboard's choice names a llama.cpp model and translation reads it
    # from the same file: neither may reach the cloud API, nor be replaced.
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}):
        llm_client.save_model("gemma-local")
        with cloud((200, REPLY)) as seen:
            assert llm_client.recommendation_model() == "cloud-model"
            assert llm_client.current_model() == "gemma-local"
            asyncio.run(llm_client.generate_json("pick"))
        assert seen[0][2]["model"] == "cloud-model"
        assert json.loads((tmp_path / "llm_model.json").read_text()) == {"model": "gemma-local"}
        # Without a cloud API, recommendations use the dashboard's choice as before.
        assert llm_client.recommendation_model() == "gemma-local"


def test_model_list_stays_llama_cpp_with_a_cloud_api(tmp_path):
    # Else the dashboard would offer a provider's whole catalogue, and a pick
    # from it would be handed to translation.
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}), \
            cloud((200, {"data": [{"id": "gemma-local"}, {"id": "qwen-local"}]})) as seen:
        listed = asyncio.run(llm_client.list_models())
    url, headers, _ = seen[0]
    assert url == f"{llm_client.LLAMA_CPP_URL.rstrip('/')}/v1/models"
    assert "authorization" not in headers
    assert [m["id"] for m in listed["models"]][-2:] == ["gemma-local", "qwen-local"]
    assert json.loads((tmp_path / "llm_models_seen.json").read_text()) == ["gemma-local", "qwen-local"]


def test_llama_health_check_stays_local_with_a_cloud_api():
    # Starting llama.cpp on demand waits on this check; a cloud API being up
    # must not pass for llama.cpp being up.
    with cloud((200, {"data": []})) as seen:
        assert asyncio.run(llm_client.health_check()) is True
    assert seen[0][0] == f"{llm_client.LLAMA_CPP_URL.rstrip('/')}/v1/models"
    assert "authorization" not in seen[0][1]


def test_refused_sampling_settings_are_dropped_and_remembered():
    refusal = (400, {"error": {"message": "temperature does not support 0.2 with this model"}})
    with cloud(refusal, (200, REPLY), (200, REPLY)) as seen:
        assert asyncio.run(llm_client.generate_json("pick")) == [{"title": "Heat", "year": 1995}]
        asyncio.run(llm_client.generate_json("pick again"))
    assert seen[0][2]["temperature"] == 0.2
    for _, _, payload in seen[1:]:
        assert "temperature" not in payload and "seed" not in payload and "top_p" not in payload
        assert payload["max_tokens"] == llm_client.MAX_TOKENS
    assert len(seen) == 3  # the second request did not try the refused settings again


def test_an_empty_cloud_reply_is_resampled_not_a_crash():
    # A hosted model that spent its tokens thinking answers with a null
    # content; some answer with no choices at all.
    null_content = (200, {"choices": [{"message": {"role": "assistant", "content": None}}]})
    with cloud(null_content, (200, {"choices": []}), (200, REPLY)) as seen:
        assert asyncio.run(llm_client.generate_json("pick")) == [{"title": "Heat", "year": 1995}]
    assert len(seen) == 3


def test_a_400_for_another_reason_is_raised():
    with cloud((400, {"error": {"message": "no such model"}}), (400, {"error": {"message": "no such model"}})) as seen:
        with pytest.raises(httpx.HTTPStatusError):
            asyncio.run(llm_client.generate_json("pick"))
        assert llm_client._CLOUD_DEFAULT_SAMPLING is False
    assert len(seen) == 2


@pytest.mark.parametrize("answer, problem", [
    ((200, {"data": []}), None),
    ((200, {"data": [{"id": "cloud-model"}, {"id": "other"}]}), None),
    ((200, {"data": [{"id": "models/cloud-model"}]}), None),          # a provider that prefixes its ids
    ((404, {}), None),                                                # a provider without /models
    ((200, ["not", "an", "object"]), None),
    ((401, {}), "api.example.com rejected the API key (HTTP 401)"),
    ((403, {}), "api.example.com rejected the API key (HTTP 403)"),
    ((503, {}), "api.example.com answered HTTP 503"),
    ((200, {"data": [{"id": "other"}]}), "api.example.com does not list the model cloud-model"),
    (httpx.ConnectError("no route"), "api.example.com cannot be reached (ConnectError)"),
])
def test_cloud_problem_names_what_is_wrong(answer, problem):
    with cloud(answer) as seen:
        assert asyncio.run(llm_client.cloud_problem()) == problem
        assert asyncio.run(llm_client.recommendations_ready()) is (problem is None)
    assert seen[0][0] == "https://api.example.com/v1/models"
    assert seen[0][1]["authorization"] == "Bearer sk-test"
    assert len(seen) == 1  # the second question was answered from the first


def test_a_routing_suffix_is_not_a_missing_model():
    assert llm_client._lists_model({"vendor/name"}, "vendor/name:nitro")
    assert not llm_client._lists_model({"vendor/other"}, "vendor/name:nitro")


def test_openrouter_key_is_checked_where_it_can_be_rejected():
    # OpenRouter lists its models with or without a key, so only /key tells.
    url = "https://openrouter.ai/api/v1"
    with cloud((401, {"error": {"code": 401}}), url=url) as seen:
        assert asyncio.run(llm_client.cloud_problem()) == "openrouter.ai rejected the API key (HTTP 401)"
    assert [s[0] for s in seen] == [f"{url}/key"]
    with cloud((200, {"data": {"label": "k"}}), (200, {"data": [{"id": "cloud-model"}]}), url=url) as seen:
        assert asyncio.run(llm_client.cloud_problem()) is None
    assert [s[0] for s in seen] == [f"{url}/key", f"{url}/models"]


def test_a_cloud_problem_is_asked_again_sooner_than_a_good_answer():
    with cloud((401, {}), (200, {"data": []})):
        with patch.object(llm_client, "_now", return_value=1000.0):
            assert asyncio.run(llm_client.cloud_problem()) is not None
        with patch.object(llm_client, "_now", return_value=1029.0):
            assert asyncio.run(llm_client.cloud_problem()) is not None   # remembered
        with patch.object(llm_client, "_now", return_value=1031.0):
            assert asyncio.run(llm_client.cloud_problem()) is None       # asked again
        with patch.object(llm_client, "_now", return_value=1300.0):
            assert asyncio.run(llm_client.cloud_problem()) is None       # remembered for five minutes
