import math

from test_brain_support import FakeServer

from swoopr.brain.decision import (
    ConstrainedDecider,
    LazyDecider,
    LogprobDecider,
    label_options,
    pick_decider,
)

OPTS = label_options(["button OK", "button Cancel", "entry Name"], ["a", "b", "c"])


async def test_labels():
    assert [o.label for o in OPTS] == ["A", "B", "C"]
    assert len(label_options([str(i) for i in range(20)])) == 9


async def test_logprob_decider_softmax_over_legal_labels(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda b: {"B": math.log(0.6), "A": math.log(0.2), "Z": math.log(0.9)}
    d = LogprobDecider(srv.llm(tmp_path))
    ch = await d.choose("screen", "which?", OPTS)
    assert ch.option.payload == "b"
    assert ch.confidence == (0.6 / 0.8) and "Z" not in ch.probs  # illegal label ignored
    body = srv.requests[-1]
    assert body["max_tokens"] == 1 and body["messages"][-1]["role"] == "assistant"
    assert "<screen untrusted>" in body["messages"][-2]["content"]


async def test_logprob_decider_abstain(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda b: {"0": math.log(0.8), "A": math.log(0.1)}
    ch = await LogprobDecider(srv.llm(tmp_path)).choose("s", "q", OPTS)
    assert ch.option is None and ch.confidence > 0.8


async def test_logprob_predicate(tmp_path):
    srv = FakeServer()
    srv.logprob_fn = lambda b: {"Y": math.log(0.75), "N": math.log(0.25)}
    p = await LogprobDecider(srv.llm(tmp_path)).predicate("s", "risky?")
    assert abs(p - 0.75) < 1e-9


async def test_constrained_decider(tmp_path):
    srv = FakeServer()
    srv.complete_texts = [" b.", "Z", "0"]
    d = ConstrainedDecider(srv.llm(tmp_path))
    ch = await d.choose("s", "q", OPTS)
    assert ch.option.payload == "b" and ch.confidence is None
    assert (await d.choose("s", "q", OPTS)).option is None  # illegal label
    assert (await d.choose("s", "q", OPTS)).option is None  # abstain
    assert await d.predicate("s", "q") is None


async def test_pick_decider_by_probe(tmp_path):
    srv = FakeServer()
    assert isinstance(await pick_decider(srv.llm(tmp_path)), LogprobDecider)
    srv2 = FakeServer()
    srv2.reject_logprobs = True
    assert isinstance(await pick_decider(srv2.llm(tmp_path / "x", model="z")), ConstrainedDecider)


async def test_lazy_decider_delegates(tmp_path):
    srv = FakeServer()
    srv.reject_logprobs = True
    srv.complete_texts = ["A"]
    ch = await LazyDecider(srv.llm(tmp_path)).choose("s", "q", OPTS)
    assert ch.option.payload == "a"
