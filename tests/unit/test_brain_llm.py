import json
import math

import pytest
from test_brain_support import SECRET, FakeServer

from swoopr.brain.llm import LLM, LLMError, softmax_logprobs
from swoopr.config import ModelConfig


async def test_stream_yields_deltas_and_records_usage(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [["hel", "lo ", "world"]]
    llm = srv.llm(tmp_path)
    out = [c async for c in llm.stream([{"role": "user", "content": "hi"}], 50)]
    assert out == ["hel", "lo ", "world"]
    assert srv.requests[0]["stream"] is True
    u = llm.ledger.records[0]
    assert (u.prompt_tokens, u.completion_tokens, u.cost) == (100, 20, 0.0001)
    assert u.first_token_ms is not None
    assert llm.ledger.summary()["calls"] == 1


async def test_complete_and_cost_estimate_from_prices(tmp_path):
    srv = FakeServer()
    srv.complete_texts = ["hello"]
    llm = srv.llm(tmp_path)
    assert await llm.complete([{"role": "user", "content": "x"}]) == "hello"
    assert llm.ledger.cost == pytest.approx(0.00002)

    # no provider cost -> estimate from prices
    def handler(request):
        import httpx

        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 100},
            },
        )

    import httpx

    llm2 = LLM(
        ModelConfig("http://x/v1", "m"),
        transport=httpx.MockTransport(handler),
        prices=(1.0, 2.0),
        cache_dir=tmp_path,
    )
    await llm2.complete([{"role": "user", "content": "x"}])
    assert llm2.ledger.cost == pytest.approx((1000 * 1.0 + 100 * 2.0) / 1e6)


async def test_api_key_header_but_never_in_repr_or_errors(tmp_path):
    srv = FakeServer()
    srv.fail_status = [401]
    llm = srv.llm(tmp_path)
    assert SECRET not in repr(llm) and SECRET not in repr(llm.cfg)
    with pytest.raises(LLMError) as ei:
        await llm.complete([{"role": "user", "content": "x"}])
    assert SECRET not in str(ei.value)
    assert srv.auth_headers[0] == f"Bearer {SECRET}"


async def test_retries_on_429_then_succeeds(tmp_path):
    srv = FakeServer()
    srv.fail_status = [429]
    srv.complete_texts = ["fine"]
    llm = srv.llm(tmp_path)
    assert await llm.complete([{"role": "user", "content": "x"}]) == "fine"
    assert len(srv.requests) == 2


async def test_stream_http_error_raises(tmp_path):
    srv = FakeServer()
    srv.fail_status = [400]
    llm = srv.llm(tmp_path)
    with pytest.raises(LLMError):
        [c async for c in llm.stream([{"role": "user", "content": "x"}], 10)]


async def test_first_token_logprobs_with_prefill(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda body: {"A": math.log(0.7), " B": math.log(0.2), "zzz": -1.0}
    llm = srv.llm(tmp_path)
    lps = await llm.first_token_logprobs(
        [{"role": "user", "content": "q"}], ["A", "B", "C"], prefill="Answer:"
    )
    assert set(lps) == {"A", "B"}  # " B" variant normalised, C absent
    last = srv.requests[-1]
    assert last["messages"][-1] == {"role": "assistant", "content": "Answer:"}
    assert last["max_tokens"] == 1 and last["logprobs"] and last["top_logprobs"] == 20
    probs = softmax_logprobs(lps)
    assert probs["A"] == pytest.approx(0.7 / 0.9)


async def test_probe_detects_logprobs_and_is_cached_on_disk(tmp_path):
    srv = FakeServer()
    llm = srv.llm(tmp_path)
    caps = await llm.ensure_caps()
    assert caps.logprobs and caps.prefill and caps.probed
    n = len(srv.requests)
    await llm.ensure_caps()
    assert len(srv.requests) == n  # memoised
    data = json.loads((tmp_path / "llm_caps.json").read_text())
    assert "http://fake.test/v1|m" in data
    llm2 = srv.llm(tmp_path)  # new instance reads the disk cache: no probe request
    assert (await llm2.ensure_caps()).logprobs
    assert len(srv.requests) == n
    llm3 = srv.llm(tmp_path, model="other")  # different model -> probes again
    await llm3.ensure_caps()
    assert len(srv.requests) > n


async def test_probe_no_logprobs(tmp_path):
    srv = FakeServer()
    srv.reject_logprobs = True
    llm = srv.llm(tmp_path)
    caps = await llm.ensure_caps()
    assert not caps.logprobs and caps.prefill
    assert await llm.first_token_logprobs([{"role": "user", "content": "q"}], ["A"]) is None


async def test_probe_without_prefill_support(tmp_path):
    srv = FakeServer()
    srv.reject_prefill = True
    llm = srv.llm(tmp_path)
    caps = await llm.ensure_caps()
    assert caps.logprobs and not caps.prefill
    await llm.first_token_logprobs([{"role": "user", "content": "q"}], ["A"], prefill="Answer:")
    assert srv.requests[-1]["messages"][-1]["role"] == "user"  # prefill dropped


async def test_openrouter_requests_usage_and_require_parameters(tmp_path):
    srv = FakeServer()
    llm = LLM(
        ModelConfig("https://openrouter.ai/api/v1", "m", SECRET),
        transport=srv.transport(),
        cache_dir=tmp_path,
    )
    await llm.first_token_logprobs([{"role": "user", "content": "q"}], ["A"])
    body = srv.requests[-1]
    assert body["usage"] == {"include": True}
    assert body["provider"] == {"require_parameters": True}


def test_softmax_empty():
    assert softmax_logprobs({}) == {}
