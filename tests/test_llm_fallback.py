"""Plan 21: refusal fallback in call_parallel.

Verifies:
  - Normal success → text returned, refused_by empty
  - Primary refuses → fallback called, refused_by=[primary]
  - Both refuse → text empty, refused_by=[primary, fallback]
  - No fallback_model → no second call, even if refusal
"""
import pytest
from unittest.mock import patch

from src import llm


class _FakeUsage:
    def __init__(self, in_t=10, out_t=5):
        self.input_tokens = in_t
        self.output_tokens = out_t


class _FakeBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class _FakeResp:
    def __init__(self, text="", stop_reason="end_turn"):
        self.content = [_FakeBlock(text)] if text else []
        self.stop_reason = stop_reason
        self.usage = _FakeUsage()
        self.model = "mock"


@pytest.fixture
def fake_client():
    class _C:
        def __init__(self):
            self.calls = []
            self.queue = []
        def messages_create(self, **kwargs):
            self.calls.append(kwargs)
            return self.queue.pop(0)

    fc = _C()

    class _Messages:
        def __init__(self, parent): self.parent = parent
        def create(self, **kw): return self.parent.messages_create(**kw)

    class _Wrap:
        def __init__(self, parent):
            self.parent = parent
            self.messages = _Messages(parent)

    fc.client = _Wrap(fc)
    return fc


def test_normal_success_no_fallback(fake_client, monkeypatch):
    fake_client.queue = [_FakeResp(text="OK", stop_reason="end_turn")]
    monkeypatch.setattr(llm, "_get_client", lambda: fake_client.client)
    result = llm.call_parallel([{
        "prompt": "p1", "model": "claude-opus-4-20250514",
        "step": "screening", "candidate_id": "1",
        "fallback_model": "claude-sonnet-4-20250514",
    }], max_workers=1)
    assert result[0]["text"] == "OK"
    assert result[0]["refused_by"] == []
    assert len(fake_client.calls) == 1, "no fallback call on normal success"


def test_primary_refuses_fallback_succeeds(fake_client, monkeypatch):
    fake_client.queue = [
        _FakeResp(text="", stop_reason="refusal"),
        _FakeResp(text="SONNET OK", stop_reason="end_turn"),
    ]
    monkeypatch.setattr(llm, "_get_client", lambda: fake_client.client)
    result = llm.call_parallel([{
        "prompt": "p1", "model": "claude-opus-4-20250514",
        "step": "screening", "candidate_id": "1",
        "fallback_model": "claude-sonnet-4-20250514",
    }], max_workers=1)
    assert result[0]["text"] == "SONNET OK"
    assert result[0]["refused_by"] == ["claude-opus-4-20250514"]
    assert len(fake_client.calls) == 2


def test_both_refuse(fake_client, monkeypatch):
    fake_client.queue = [
        _FakeResp(text="", stop_reason="refusal"),
        _FakeResp(text="", stop_reason="refusal"),
    ]
    monkeypatch.setattr(llm, "_get_client", lambda: fake_client.client)
    result = llm.call_parallel([{
        "prompt": "p1", "model": "claude-opus-4-20250514",
        "step": "screening", "candidate_id": "1",
        "fallback_model": "claude-sonnet-4-20250514",
    }], max_workers=1)
    assert result[0]["text"] == ""
    assert result[0]["refused_by"] == [
        "claude-opus-4-20250514", "claude-sonnet-4-20250514",
    ]
    assert len(fake_client.calls) == 2, "no third retry on dual refusal"


def test_no_fallback_specified_no_second_call(fake_client, monkeypatch):
    fake_client.queue = [_FakeResp(text="", stop_reason="refusal")]
    monkeypatch.setattr(llm, "_get_client", lambda: fake_client.client)
    result = llm.call_parallel([{
        "prompt": "p1", "model": "claude-opus-4-20250514",
        "step": "screening", "candidate_id": "1",
    }], max_workers=1)
    assert result[0]["text"] == ""
    # No fallback configured → no refused_by recorded by the fallback path.
    assert result[0]["refused_by"] == []
    assert len(fake_client.calls) == 1


def test_primary_already_sonnet_no_fallback_when_equal(fake_client, monkeypatch):
    # Even if fallback_model == primary, never repeat the same call.
    fake_client.queue = [_FakeResp(text="", stop_reason="refusal")]
    monkeypatch.setattr(llm, "_get_client", lambda: fake_client.client)
    result = llm.call_parallel([{
        "prompt": "p1", "model": "claude-sonnet-4-20250514",
        "step": "screening", "candidate_id": "1",
        "fallback_model": "claude-sonnet-4-20250514",
    }], max_workers=1)
    assert result[0]["text"] == ""
    assert result[0]["refused_by"] == []
    assert len(fake_client.calls) == 1
