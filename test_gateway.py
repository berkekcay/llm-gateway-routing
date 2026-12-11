"""Routing and fallback without any model: litellm.completion is replaced by a fake."""

from types import SimpleNamespace

import pytest

import gateway_app as gw


class FakeLiteLLM:
    def __init__(self, failing=()):
        self.failing = set(failing)
        self.calls = []

    def __call__(self, model, messages, **kwargs):
        self.calls.append(model)
        if model in self.failing:
            raise TimeoutError(f"{model} timed out")
        return {
            "choices": [{"message": {"content": f" answer from {model} "}}],
            "usage": SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        } | {}


class Resp(dict):
    """litellm responses are dicts with a .usage attribute."""


@pytest.fixture
def fake(monkeypatch):
    def install(failing=()):
        stub = FakeLiteLLM(failing)

        def completion(model, messages, **kwargs):
            raw = stub(model, messages, **kwargs)
            resp = Resp(choices=raw["choices"])
            resp.usage = raw["usage"]
            return resp

        monkeypatch.setattr(gw.litellm, "completion", completion)
        monkeypatch.setattr(gw, "ROUTES", {"easy": "test/easy", "hard": "test/hard"})
        monkeypatch.setattr(gw, "FALLBACK_MODEL", "test/fallback")
        monkeypatch.setattr(gw, "EXTRA_PRICES", {"test/easy": (1.0, 2.0), "test/hard": (10.0, 20.0)})
        return stub

    return install


def test_each_task_goes_to_its_model(fake):
    stub = fake()
    assert gw.route("easy", "p").model == "test/easy"
    assert gw.route("hard", "p").model == "test/hard"
    assert stub.calls == ["test/easy", "test/hard"]


def test_unknown_task_is_an_error(fake):
    fake()
    with pytest.raises(ValueError, match="unknown task"):
        gw.route("medium", "p")


def test_primary_error_falls_back_once(fake):
    stub = fake(failing={"test/hard"})
    result = gw.route("hard", "p")
    assert result.fell_back and result.model == "test/fallback"
    assert "TimeoutError" in result.error
    assert stub.calls == ["test/hard", "test/fallback"]


def test_failing_fallback_raises_instead_of_looping(fake):
    stub = fake(failing={"test/hard", "test/fallback"})
    with pytest.raises(TimeoutError):
        gw.route("hard", "p")
    assert stub.calls == ["test/hard", "test/fallback"]


def test_no_fallback_when_the_primary_is_the_fallback(fake):
    stub = fake(failing={"test/fallback"})
    with pytest.raises(TimeoutError):
        gw.call_model("test/fallback", "p")
    assert stub.calls == ["test/fallback"]


def test_cost_comes_from_token_counts(fake):
    fake()
    easy = gw.route("easy", "p")
    hard = gw.route("hard", "p")
    assert easy.cost_usd == pytest.approx((10 * 1.0 + 5 * 2.0) / 1_000_000)
    assert hard.cost_usd == pytest.approx((10 * 10.0 + 5 * 20.0) / 1_000_000)
    assert easy.text == "answer from test/easy"


def test_local_models_cost_nothing():
    assert gw.price("ollama/llama3.1:8b", 1000, 1000) == 0.0
