"""Typed outcomes: decisions are made in code, never in delivered text.

The observed symptoms this file pins: a promo email produced "no reply
needed ... well below your bar for a ping", a digest produced "I'm not
pinging you about it", and a failed write produced "no response needed -
already reported". Those are decisions, not messages.

Triage covers every feed proposal. Quiet hours hold a low-urgency note
only after the agent has decided it is worth sending.
"""

from __future__ import annotations

import pytest
from fakes import FakeProvider, FakeSurfaceConnector, FakeTranscript, held_texts, triage_turn
from test_agent_loop import LoopKit, _event, _msg

from aether.config import AgentConfig, AppConfig
from aether.llm.types import ToolCall, Turn


def _notify(text: str) -> Turn:
    return Turn(tool_calls=[ToolCall(id="n1", name="notify_user", arguments={"content": text})])


def _offered(provider: FakeProvider, call_index: int = 0) -> set[str]:
    return {tool.name for tool in provider.calls[call_index][2]}


# ---------------------------------------------------------------------------
# 1. free text on a proactive turn is internal
# ---------------------------------------------------------------------------


async def test_a_proactive_turn_that_returns_free_text_delivers_nothing() -> None:
    provider = FakeProvider(
        [Turn(text="no reply needed - well below your bar for a ping"), triage_turn("internal")]
    )
    kit = LoopKit(provider)
    kit.events.events[1] = _event(1)

    await kit.loop._tick()

    assert kit.connector.sent == []
    payload = kit.traces.created[-1]["payload"]
    assert payload["internal"] == "no reply needed - well below your bar for a ping"
    assert payload["outcome"] == "none"
    assert payload["triage"]["delivered"] is False
    assert "reply" not in payload


async def test_a_useful_free_text_message_is_delivered_after_triage() -> None:
    note = "The invoice is due tomorrow — want me to draft the reply?"
    provider = FakeProvider([Turn(text=note), triage_turn("send")])
    kit = LoopKit(provider)
    kit.events.events[1] = _event(1)

    await kit.loop._tick()

    assert kit.connector.sent == [note]
    payload = kit.traces.created[-1]["payload"]
    assert payload["outcome"] == "notify"
    assert payload["triage"]["delivered"] is True
    # the trace records that the model actually had the tool this turn
    assert payload["outcome_tools"] == ["message__ask", "message__send"]
    # the delivered words are not repeated under Internal
    assert "internal" not in payload


@pytest.mark.parametrize(
    "note",
    [
        "No new message required.",
        "No new action needed for the Reddit notification.",
        "[No message needed for routine promotional email]",
        "You received a promotional email [E110], but no reply or action is needed.",
    ],
)
async def test_a_terminal_send_cannot_bypass_triage(note):
    provider = FakeProvider([Turn(tool_calls=[ToolCall("n", "message__send", {"text": note})])])
    kit = LoopKit(provider, config=AppConfig(agent=AgentConfig(quiet_hours="00:00-00:00")))
    kit.events.events[1] = _event(1)
    await kit.loop._tick()
    assert len(provider.calls) == 1
    assert kit.connector.sent == []
    assert await held_texts(kit.loop) == []
    assert kit.traces.created[-1]["payload"]["outcome"] == "none"


async def test_routine_feed_send_still_requires_a_positive_decision():
    provider = FakeProvider([_notify("There is a new job listing."), triage_turn("internal")])
    kit = LoopKit(provider)
    await kit.loop._turn([], [_event(1)])
    assert _offered(provider, 1) == {"decide_message"}
    assert kit.connector.sent == []


async def test_requested_status_is_not_a_feed_message():
    kit = LoopKit(FakeProvider([Turn(text="No reply needed.")]))
    kit.loop.submit_message(_msg("Do I need to reply?"))
    await kit.loop._tick()
    assert kit.connector.sent == ["No reply needed."]


async def test_a_failed_terminal_triage_never_sends():
    kit = LoopKit(FakeProvider([_notify("some note"), Turn(text="send")]))
    await kit.loop._turn([], [_event(1)])
    assert kit.connector.sent == []
    assert not kit.traces.created[-1]["payload"]["triage"]["delivered"]


async def test_a_failed_triage_keeps_the_note_internal() -> None:
    provider = FakeProvider([Turn(text="a note that must not slip out"), Turn(text="no decision")])
    kit = LoopKit(provider)
    kit.events.events[1] = _event(1)

    await kit.loop._tick()

    assert kit.connector.sent == []
    payload = kit.traces.created[-1]["payload"]
    assert payload["internal"] == "a note that must not slip out"
    assert payload["triage"]["delivered"] is False


# ---------------------------------------------------------------------------
# 2. an answer turn delivers reply, never internal_notes
# ---------------------------------------------------------------------------


async def test_an_answer_turn_delivers_only_reply_and_keeps_notes_internal() -> None:
    provider = FakeProvider(
        [
            Turn(
                tool_calls=[
                    ToolCall(
                        id="r1",
                        name="reply_user",
                        arguments={
                            "reply": "Here is the answer.",
                            "internal_notes": "SECRET-INTERNAL-NOTE",
                        },
                    )
                ]
            ),
            Turn(text="second answer"),
        ]
    )
    kit = LoopKit(provider)

    kit.loop.submit_message(_msg("first question"))
    await kit.loop._tick()

    assert kit.connector.sent == ["Here is the answer."]
    payload = kit.traces.created[-1]["payload"]
    assert payload["reply"] == "Here is the answer."
    assert payload["internal_notes"] == "SECRET-INTERNAL-NOTE"

    kit.loop.submit_message(_msg("second question"))
    await kit.loop._tick()

    assert kit.connector.sent == ["Here is the answer.", "second answer"]
    later = "\n".join(message.text for message in provider.calls[1][1])
    assert "SECRET-INTERNAL-NOTE" not in later


# ---------------------------------------------------------------------------
# 3. one send tool: the turn type chooses reply or notify
# ---------------------------------------------------------------------------


async def test_one_send_is_a_reply_when_the_user_spoke_first() -> None:
    provider = FakeProvider(
        [
            Turn(
                tool_calls=[
                    ToolCall(
                        id="s1",
                        name="message__send",
                        arguments={
                            "text": "Here is the answer.",
                            "internal_notes": "SECRET-INTERNAL-NOTE",
                        },
                    )
                ]
            ),
        ]
    )
    kit = LoopKit(provider)

    kit.loop.submit_message(_msg("first question"))
    await kit.loop._tick()

    assert kit.connector.sent == ["Here is the answer."]
    payload = kit.traces.created[-1]["payload"]
    assert payload["outcome"] == "reply"
    assert payload["internal_notes"] == "SECRET-INTERNAL-NOTE"


async def test_one_send_is_a_proactive_note_when_unprompted() -> None:
    provider = FakeProvider(
        [
            Turn(
                tool_calls=[
                    ToolCall(
                        id="s1",
                        name="message__send",
                        arguments={"text": "the invoice is due tomorrow [E110]"},
                    )
                ]
            ),
            triage_turn("send"),
        ]
    )
    kit = LoopKit(provider)
    kit.events.events[1] = _event(1)

    await kit.loop._tick()

    assert kit.connector.sent == ["the invoice is due tomorrow"]
    assert kit.traces.created[-1]["payload"]["outcome"] == "notify"


async def test_the_old_mid_turn_note_tool_is_never_offered() -> None:
    # the consolidation deleted message__note/send_chat_message: a send is
    # the only door, so no unguarded side channel can exist on either turn
    solicited = FakeProvider([Turn(text="ok")])
    kit = LoopKit(solicited)
    kit.loop.submit_message(_msg("hello"))
    await kit.loop._tick()
    assert "message__note" not in _offered(solicited)
    assert "send_chat_message" not in _offered(solicited)
    assert "message__send" in _offered(solicited)

    unprompted = FakeProvider([Turn(text="ok"), triage_turn("internal")])
    kit = LoopKit(unprompted)
    kit.events.events[1] = _event(1)
    await kit.loop._tick()
    assert "message__note" not in _offered(unprompted)
    assert "send_chat_message" not in _offered(unprompted)
    assert "message__send" in _offered(unprompted)


# ---------------------------------------------------------------------------
# 4. quiet hours hold a proactive note, never drop it
# ---------------------------------------------------------------------------


async def test_a_proactive_send_in_quiet_hours_is_held_then_batched() -> None:
    provider = FakeProvider([_notify("saw the mail"), triage_turn("send")])
    kit = LoopKit(provider, config=AppConfig(agent=AgentConfig(quiet_hours="00:00-23:59")))
    kit.events.events[1] = _event(1, salience=0.0)

    await kit.loop._tick()

    # the tool was offered and the model sent; the words wait, not vanish
    assert "message__send" in _offered(provider)
    assert kit.connector.sent == []
    assert await held_texts(kit.loop) == ["saw the mail"]
    assert "chat_refs" not in kit.traces.created[-1]["payload"]

    kit.loop._config.agent.quiet_hours = None
    kit.loop.reparse_quiet_hours()
    await kit.loop._tick()  # nothing new — the batch flushes on its own

    assert kit.connector.sent == ["While it was quiet:\n\nsaw the mail"]
    assert await held_texts(kit.loop) == []


async def test_an_urgent_note_breaks_quiet_hours_immediately() -> None:
    provider = FakeProvider([_notify("prod is down — on it"), triage_turn("send")])
    kit = LoopKit(provider, config=AppConfig(agent=AgentConfig(quiet_hours="00:00-23:59")))
    kit.events.events[1] = _event(1, salience=9.0)

    await kit.loop._tick()

    assert kit.connector.sent == ["prod is down — on it"]
    assert await held_texts(kit.loop) == []


async def test_private_reply_only_reaches_requesting_chat():
    kit = LoopKit(FakeProvider([Turn(text="private-marker")]))
    kit.connector.name = "telegram"
    other = FakeSurfaceConnector("discord")
    kit.loop._surfaces.connectors.append(other)
    kit.loop.submit_message(_msg("read my mail"))
    await kit.loop._tick()
    assert kit.connector.sent == ["private-marker"]
    assert other.sent == []


async def test_only_the_exact_reviewed_capture_can_repeat():
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from test_native_tools import NativeKit

    kit = LoopKit(None)
    native = NativeKit()
    kit.loop._tools = native.registry
    params = {"reason": "morning"}
    now = datetime.now(UTC)
    call = ToolCall(
        "s",
        "schedule_action",
        {
            "run_at": "2099-01-01T00:00:00+00:00",
            "label": "morning",
            "tool_name": "request_screen_capture",
            "params": params,
        },
    )
    from aether.origin import owner_message, use_origin

    with use_origin(owner_message()):
        assert (await kit.loop.execute_tool(call)).status == "pending"
    assert not native.scheduler.created
    approval = kit.approvals.created[0]
    approval.status = "approved"
    await kit.loop.execute_decision(approval.id, "approved")
    action = SimpleNamespace(
        id=1, label="morning", run_at=now, payload=native.scheduler.created[0]["payload"]
    )
    assert (await kit.loop.execute_scheduled(action)).status == "ok"
    assert native.box.take() == "morning"
    action.payload["params"] = {"reason": "changed"}
    assert (await kit.loop.execute_scheduled(action)).status == "pending"
    assert native.box.take() is None


async def test_held_private_note_keeps_its_destination():
    kit = LoopKit(None, config=AppConfig(agent=AgentConfig(quiet_hours="00:00-23:59")))
    other = FakeSurfaceConnector("discord")
    kit.loop._surfaces.connectors.append(other)
    await kit.loop.note_to_user("private-marker", channel="telegram")
    kit.loop._quiet = None
    await kit.loop.flush_held()
    assert kit.connector.sent == ["While it was quiet:\n\nprivate-marker"]
    assert not other.sent


async def test_proactive_private_note_skips_unenrolled_destination():
    kit = LoopKit(FakeProvider([_notify("private-marker"), triage_turn("send")]))
    other = FakeSurfaceConnector("discord")
    kit.loop._surfaces.connectors.append(other)
    kit.events.events[1] = _event(1)
    await kit.loop._tick()
    assert kit.connector.sent == ["private-marker"]
    assert not other.sent


async def test_explicit_search_and_generation_rules_wait_for_review():
    from test_media_generate import generator
    from test_native_tools import NativeKit
    from test_web_tools import FakeCounters, FakeResolver, tools

    from aether.config import AuthzRule

    requests = []
    kit = LoopKit(
        None, rules=[AuthzRule(tool_pattern="web__search|media__generate", decision="approve")]
    )
    kit.loop._tools = NativeKit(
        web=tools(FakeResolver("fake"), FakeCounters(), requests.append),
        generator=generator(handler=requests.append),
    ).registry
    for name, field in [("web__search", "query"), ("media__generate", "prompt")]:
        result = await kit.loop.execute_tool(ToolCall(name, name, {field: "private-marker"}))
        assert result.status == "pending"
    assert requests == []
    assert [a.review["fields"]["destination"] for a in kit.approvals.created] == [
        "Tavily",
        "pollinations",
    ]


async def test_direct_image_generation_runs_without_a_second_prompt():
    import httpx
    from test_media_generate import _PNG, generator
    from test_native_tools import NativeKit

    from aether.origin import owner_message, use_origin

    kit = LoopKit(None)
    kit.loop._tools = NativeKit(
        generator=generator(handler=lambda request: httpx.Response(200, content=_PNG))
    ).registry
    with use_origin(owner_message({"surface": "telegram", "message_ids": ["2"]})):
        result = await kit.loop.execute_tool(ToolCall("a", "media__generate", {"prompt": "a tree"}))
    assert result.status == "ok", result.content
    assert not kit.approvals.created


@pytest.mark.parametrize(
    "proposal",
    [
        _notify("Pay [invoice] by 5 [E117]."),
        Turn(text="Pay [invoice] by 5 ([P2], [E110])."),
        Turn(text="Pay [invoice] by 5 [E110 | Mail | yesterday]."),
    ],
)
async def test_clean_feed_text_is_triaged_before_quiet_hours(proposal):
    provider = FakeProvider([proposal, triage_turn("send")])
    kit = LoopKit(provider, config=AppConfig(agent=AgentConfig(quiet_hours="00:00-00:00")))
    await kit.loop._turn([], [_event(1)])
    assert "Pay [invoice] by 5." in provider.calls[1][1][0].text
    assert await held_texts(kit.loop) == ["Pay [invoice] by 5."]


async def test_source_only_notes_stay_internal_and_ask_options_are_cleaned():
    question = Turn(
        tool_calls=[
            ToolCall(
                "ask",
                "message__ask",
                {"question": "Which date [E11]?", "options": ["Friday [P2]", "Monday"]},
            )
        ]
    )
    kit = LoopKit(FakeProvider([_notify("[E110]."), question, triage_turn("send")]))
    await kit.loop._turn([], [_event(1)])
    assert not kit.connector.sent
    await kit.loop._turn([], [_event(2)])
    assert len(kit.connector.sent) == 1
    assert "Which date?" in kit.connector.sent[0] and "Friday" in kit.connector.sent[0]
    assert "[" not in kit.connector.sent[0]


async def test_feed_replay_without_history_is_per_destination_and_allows_changed_facts():
    notes = ["Call at 4 [E110].", "The call starts at 4.", "Call at 4 [E117].", "Call at 5."]
    kit = LoopKit(FakeProvider([t for n in notes for t in (_notify(n), triage_turn("send"))]))
    await kit.loop._turn([], [_event(1)])
    other = FakeSurfaceConnector("discord")
    kit.loop._config.messaging.discord.owner_id = 1
    kit.loop._surfaces.connectors.append(other)
    await kit.loop._turn([], [_event(2)])
    assert kit.connector.sent == ["Call at 4."]
    assert other.sent == ["The call starts at 4."]
    kit.loop._surfaces.connectors.remove(other)
    changed = _event(3)
    changed.payload["result"] = "new poll"
    await kit.loop._turn([], [changed])
    assert kit.connector.sent == ["Call at 4."]
    await kit.loop._turn([], [changed])
    assert kit.connector.sent == ["Call at 4.", "Call at 5."]


async def test_feed_replay_does_not_mark_failed_sends_or_suppress_time_changes():
    from unittest.mock import AsyncMock

    history = FakeTranscript([{"direction": "out", "text": "Call at 4.", "surface": "telegram"}])
    kit = LoopKit(
        FakeProvider(
            [_notify("Call at 5."), triage_turn("send"), _notify("Call at 5."), triage_turn("send")]
        ),
        transcript=history,
    )
    send = kit.connector.send_to_user
    kit.connector.send_to_user = AsyncMock(return_value=None)
    await kit.loop._turn([], [_event(1)])
    kit.connector.send_to_user.assert_awaited_once()
    kit.connector.send_to_user = send
    await kit.loop._turn([], [_event(1)])
    assert kit.connector.sent == ["Call at 5."]
