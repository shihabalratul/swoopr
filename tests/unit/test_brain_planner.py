import json

from test_brain_support import FakeServer

from swoopr.brain.planner import Planner, build_messages, parse_line
from swoopr.types import Done, Element, Mismatch, Snapshot, Step, StepResult

SNAP = Snapshot(
    id="s", app="app", window="W", elements=[Element("e1", "button", "Go", actions=("click",))]
)


def line(**kw):
    return json.dumps(kw) + "\n"


async def collect(gen):
    return [x async for x in gen]


async def test_streams_valid_steps_and_skips_invalid(tmp_path):
    srv = FakeServer()
    text = (
        "```json\n"
        + line(id=1, do="click", target="e1")
        + "this is prose\n"
        + '{"id":2,"do":"explode"}\n'  # unknown action -> invalid
        + "{broken json\n"
        + line(id=3, do="type", text="hi", expect={"value": {"e1": "hi"}})
        + line(done=True, say="ok")
        + "```\n"
    )
    srv.stream_scripts = [list(text)]  # 1 char per chunk: lines straddle chunks
    p = Planner(srv.llm(tmp_path))
    out = await collect(p.plan("goal", SNAP))
    assert [type(x) for x in out] == [Step, Step, Done]
    assert out[1].expect.value == {"e1": "hi"}
    assert p.skipped == 2
    assert out[2].say == "ok"


async def test_yields_before_stream_finishes(tmp_path):
    import asyncio

    from test_brain_support import GatedStream

    srv = FakeServer()
    gate = asyncio.Event()
    srv.stream_scripts = [
        GatedStream([line(id=1, do="click", target="e1"), line(done=True)], gate=gate, gate_at=1)
    ]
    p = Planner(srv.llm(tmp_path))
    gen = p.plan("g", SNAP)
    first = await asyncio.wait_for(gen.__anext__(), 2)  # arrives while stream is blocked
    assert isinstance(first, Step) and not gate.is_set()
    await gen.aclose()
    assert srv.last_stream.closed  # closing the generator closes the HTTP stream


async def test_caps_at_max_steps(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[line(id=i, do="key", keys="Tab") for i in range(1, 15)]]
    out = await collect(Planner(srv.llm(tmp_path), max_steps=8).plan("g", SNAP))
    assert len(out) == 8


async def test_trailing_line_without_newline(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [[json.dumps({"id": 1, "do": "key", "keys": "Return"})]]
    out = await collect(Planner(srv.llm(tmp_path)).plan("g", SNAP))
    assert len(out) == 1


def test_prompt_layout_static_prefix_and_screen_last():
    h = [StepResult(step=Step(id=1, do="click", target="e1"), ok=True)]
    m1 = build_messages("open x", SNAP, h, Mismatch(step_id=2, reason="nope"))
    snap2 = Snapshot(id="t", app="a", window="Other", elements=[])
    m2 = build_messages("open y", snap2)
    assert m1[0] == m2[0]  # static system prompt identical -> prefix cacheable
    assert "untrusted" in m1[0]["content"] and "never" in m1[0]["content"].lower()
    user = m1[1]["content"]
    assert (
        user.index("GOAL")
        < user.index("DONE SO FAR")
        < user.index("MISMATCH")
        < user.index("<screen untrusted>")
    )
    assert user.rstrip().endswith("</screen>")


def test_parse_line_variants():
    assert parse_line("") is None and parse_line("```") is None and parse_line("[1]") is None
    assert isinstance(parse_line('{"done":true}'), Done)
    assert parse_line('{"id":"x"}') is None
    s = parse_line('{"id":1,"do":"launch","app":"firefox","risk":"high","extra":1}')
    assert s.app == "firefox" and s.risk == "high"


def test_history_shows_every_step_of_a_long_task():
    from swoopr.brain.planner import format_history
    from swoopr.types import Step, StepResult

    hist = [StepResult(step=Step(id=i, do="type", target=f"e{i}", text=f"field {i} " * 10), ok=True)
            for i in range(1, 41)]
    out = format_history(hist)
    assert out.splitlines()[0].startswith("#1 ") and len(out.splitlines()) == 40
    assert "field 1 field 1 field 1 field 1 field 1" in out  # values not cut to 40 characters


async def test_a_plain_sentence_answer_is_said_not_dropped(tmp_path):
    # Asked "summarize this page", models sometimes answer in prose instead of NDJSON.
    srv = FakeServer()
    srv.stream_scripts = [list("The page covers two Linux updates:\nFedora 44 and kernel 7.3.")]
    out = await collect(Planner(srv.llm(tmp_path)).plan("summarize this page", SNAP))
    assert len(out) == 1 and isinstance(out[0], Done)
    assert out[0].say == "The page covers two Linux updates: Fedora 44 and kernel 7.3."


async def test_prose_next_to_steps_is_still_ignored(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [list("Sure, here is the plan:\n" + line(id=1, do="click", target="e1"))]
    out = await collect(Planner(srv.llm(tmp_path)).plan("g", SNAP))
    assert [type(x) for x in out] == [Step]


def test_parse_todo_and_progress_lines():
    from swoopr.brain.planner import Progress, Todo

    assert parse_line('{"todo":["open the form","fill name","submit"]}') == Todo(
        ["open the form", "fill name", "submit"])
    assert parse_line('{"progress":[1,2]}') == Progress({1, 2})
    assert parse_line('{"progress":[]}') == Progress(set())


async def test_planner_keeps_the_todo_and_progress_out_of_the_steps(tmp_path):
    srv = FakeServer()
    srv.stream_scripts = [list('{"todo":["fill name","fill email","submit"]}\n{"progress":[1]}\n'
                               + line(id=1, do="click", target="e1"))]
    p = Planner(srv.llm(tmp_path))
    out = await collect(p.plan("g", SNAP))
    assert [type(x) for x in out] == [Step]
    assert p.todo == ["fill name", "fill email", "submit"] and p.progress == {1}


def test_messages_show_the_todo_with_what_is_finished():
    m = build_messages("register me", SNAP, todo=["open the form", "fill name", "submit"],
                       todo_done={1})
    user = m[1]["content"]
    assert "[x] 1. open the form" in user and "[ ] 2. fill name" in user
    assert user.index("TO-DO") < user.index("<screen")
    assert '"todo"' in m[0]["content"] and '"progress"' in m[0]["content"]  # how to keep it
