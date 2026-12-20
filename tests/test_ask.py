import json
import sqlite3

from ask import (_load_dotenv, _openrouter_chat_completion, provider_config,
                 run_question)
from factorykg.ingest import db_connect


def test_tool_call_loop_executes_tool_and_returns_contract(tmp_path):
    db_path = tmp_path / "empty.sqlite"
    db = db_connect(db_path); db.close()
    payloads = []
    responses = [
        {"choices":[{"message":{"role":"assistant","content":None,"tool_calls":[
            {"id":"call-1","type":"function","function":{"name":"count_unreceived_pos","arguments":"{\"approval_month\":\"2026-11\"}"}}]}}],"usage":{"total_tokens":12}},
        {"choices":[{"message":{"role":"assistant","content":"There were no matching POs in this database."}}],"usage":{"total_tokens":9}},
    ]
    def fake_chat(host, api_key, payload):
        payloads.append(payload)
        return responses.pop(0)
    result = run_question("How many November POs are unreceived?", "test-model", "https://ollama.com", "fake-key", db_path, fake_chat)
    assert result["answer"] == "There were no matching POs in this database."
    assert result["tool_calls"] == [{"name":"count_unreceived_pos","arguments":{"approval_month":"2026-11"},
                                      "seconds":result["tool_calls"][0]["seconds"],"source_record_ids":[]}]
    assert result["api_requests"] == 2
    assert result["tokens"] == 21
    assert len(payloads) == 2
    assert payloads[0]["model"] == "test-model"
    assert payloads[1]["messages"][-1]["role"] == "tool"
    assert payloads[1]["messages"][-1]["tool_call_id"] == "call-1"
    assert all(k in result for k in ("answer","sources","tool_calls","seconds","tokens"))


def test_dotenv_loads_missing_values_without_overriding_shell(tmp_path, monkeypatch):
    envfile = tmp_path / ".env"
    envfile.write_text('OLLAMA_API_KEY="local-secret-value"\nDESTILA_MODEL=gemma4\n# comment\n', encoding="utf-8")
    monkeypatch.setenv("DESTILA_MODEL", "shell-model")
    monkeypatch.delenv("OLLAMA_API_KEY", raising=False)
    _load_dotenv(envfile)
    import os
    assert os.environ["OLLAMA_API_KEY"] == "local-secret-value"
    assert os.environ["DESTILA_MODEL"] == "shell-model"


def test_provider_config_keeps_ollama_default_and_uses_openrouter_vars():
    ollama = provider_config({})
    assert ollama == {"provider":"ollama", "host":"https://ollama.com",
                      "model":"deepseek-v4.1-flash", "api_key":None}
    openrouter = provider_config({"LLM_PROVIDER":"openrouter", "OPENROUTER_API_KEY":"or-test",
                                  "OPENROUTER_MODEL":"openrouter/free"})
    assert openrouter == {"provider":"openrouter", "host":"https://openrouter.ai/api/v1",
                          "model":"openrouter/free", "api_key":"or-test"}


def test_openrouter_transport_uses_openai_sdk_and_common_payload(monkeypatch):
    import sys
    from types import SimpleNamespace
    captured = {}
    class Response:
        def model_dump(self): return {"choices":[{"message":{"content":"ok"}}],"usage":{"total_tokens":4}}
    class FakeClient:
        def __init__(self, **kwargs): captured["client"] = kwargs
        def close(self): captured["closed"] = True
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs): captured["payload"] = kwargs; return Response()
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=FakeClient))
    payload = {"model":"openrouter/free","messages":[{"role":"user","content":"hi"}],"tools":[],"stream":False}
    result = _openrouter_chat_completion("https://openrouter.ai/api/v1", "or-test", payload)
    assert captured["client"] == {"base_url":"https://openrouter.ai/api/v1","api_key":"or-test"}
    assert captured["payload"] == payload
    assert captured["closed"] is True
    assert result["usage"]["total_tokens"] == 4


def test_openrouter_uses_same_tool_call_loop(tmp_path):
    db_path = tmp_path / "empty.sqlite"; db = db_connect(db_path); db.close()
    responses = [
        {"choices":[{"message":{"tool_calls":[{"id":"or-call","type":"function","function":{"name":"book_guidance","arguments":"{\"query\":\"lead time\",\"limit\":1}"}}]}}],"usage":{"total_tokens":3}},
        {"choices":[{"message":{"content":"I don't know: no relevant passage was found."}}],"usage":{"total_tokens":5}},
    ]
    def fake_chat(host, api_key, payload): return responses.pop(0)
    result = run_question("What do the books say about lead time?", "openrouter/free",
                          "https://openrouter.ai/api/v1", "or-test", db_path,
                          chat_fn=fake_chat, provider="openrouter")
    assert result["tool_calls"][0]["name"] == "book_guidance"
    assert result["tokens"] == 8
    assert result["answer"].startswith("I don't know")


def test_question_api_request_limit_stops_before_next_call(tmp_path):
    db_path = tmp_path / "empty.sqlite"; db = db_connect(db_path); db.close()
    calls = []
    def fake_chat(host, api_key, payload):
        calls.append(payload)
        return {"choices":[{"message":{"tool_calls":[{"id":"c1","type":"function","function":{"name":"count_unreceived_pos","arguments":"{\"approval_month\":\"2026-11\"}"}}]}}]}
    result = run_question("count", "model", "host", None, db_path, fake_chat, max_api_requests=1)
    assert len(calls) == 1
    assert "API request limit (1) reached" in result["answer"]


def test_live_request_budget_counts_failed_transport_attempts(monkeypatch):
    from evals.run_live_openrouter import RequestBudget
    attempts = []
    def failing_transport(host, api_key, payload):
        attempts.append(1)
        raise RuntimeError("simulated rate limit")
    monkeypatch.setattr("ask._openrouter_chat_completion", failing_transport)
    budget = RequestBudget(1)
    import pytest
    with pytest.raises(RuntimeError, match="simulated rate limit"):
        budget("host", "key", {})
    assert budget.requests == 1
    with pytest.raises(RuntimeError, match="Global API request cap"):
        budget("host", "key", {})
    assert len(attempts) == 1
