"""Synthetic private chats only. No model keys or personal configuration needed."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fakes import FakeProvider, FakeTranscript
from test_agent_loop import LoopKit, _msg

from aether.agent.tools import register_native_tools
from aether.chat import ChatHistory
from aether.chat.search import RESULT_CHARS, TranscriptQuery, align_chat_search, week_start
from aether.connectors.registry import ToolRegistry
from aether.llm.types import ToolCall, Turn
from aether.memory.crypto import Cipher, generate_key_b64
from aether.origin import owner_message, use_origin
from aether.scope import AccessChanged, RecallScope, use_scope

HOME = RecallScope("telegram", "1", "test", "1", "1")
OTHER = RecallScope("telegram", "1", "test", "1", "2")
SUN = datetime(2026, 12, 20, 18, 29, tzinfo=UTC)  # 23:59 in Kolkata
MON = SUN + timedelta(minutes=1)


def registry(history, **kwargs):
    tools = ToolRegistry()
    register_native_tools(
        registry=tools,
        transcript=history,
        timezone="Asia/Kolkata",
        events=None,
        surfaces=None,
        entities=None,
        approvals=None,
        scheduler=None,
        capture_box=None,
        **kwargs,
    )
    return tools


def test_weeks_are_calendar_dates_not_168_hour_slices():
    assert week_start(date(2027, 1, 1)) == date(2026, 12, 28)
    tz = ZoneInfo("America/New_York")
    parsed = TranscriptQuery.parse(
        {"query": "What did we discuss last week?"}, tz, now=datetime(2026, 3, 9, 7, tzinfo=UTC)
    )
    assert not parsed.terms
    assert parsed.start == datetime(2026, 3, 2, 5, tzinfo=UTC)
    assert parsed.end == datetime(2026, 3, 9, 4, tzinfo=UTC)


@pytest.mark.parametrize(
    "args",
    [
        {"start": "not a date"},
        {"start": "2026-12-15", "end": "2026-12-14"},
        {"end": "2026-03-01", "source": "memory", "query": "find"},
        {"event_id": 1, "source": "conversation"},
        {"source": "conversation"},
    ],
)
async def test_no_bad_filter_falls_back_to_unbounded_search(args):
    history = AsyncMock()
    result = await registry(history).execute_outcome("memory__search", args)
    assert result.status == "refused"
    history.search.assert_not_awaited()


async def test_rolling_context_keeps_exchanges_across_monday_without_a_weekly_reset():
    rows = [
        {
            "surface": "telegram",
            "direction": d,
            "exchange": str(i),
            "text": f"{d}-{i}",
            "at": at.isoformat(),
        }
        for i in range(10)
        for d, at in [("in", SUN), ("out", MON)]
    ]
    kit = LoopKit(None, transcript=FakeTranscript(rows))
    with use_scope(HOME):
        messages = await kit.loop._transcript_messages([_msg("and the second one?")])
        assert (
            len(messages) == 8
            and messages[0].text.endswith("in-6")
            and messages[-1].text == "out-9"
        )
        assert len(await kit.loop._transcript_messages([_msg("thanks!")])) == 2
        kit.loop._transcript.rows[-1]["text"] = "start " + "x" * 10000 + " end"
        messages = await kit.loop._transcript_messages([_msg("shorten it")])
        assert len(messages) == 2 and sum(len(m.text) for m in messages) <= 6000
        assert messages[-1].text.endswith("end") and "…" in messages[-1].text


@pytest.fixture
async def archive(db):
    history = ChatHistory(db, Cipher.from_b64(generate_key_b64()))
    with use_scope(OTHER):
        await history.append("telegram", "in", "Orion relinked", exchange="before", at=SUN)
    with use_scope(HOME):
        await history.append("telegram", "in", "Orion venue is Cedar", exchange="before", at=SUN)
        await history.append(
            "telegram", "out", "Book the room using psql -d acorn", exchange="before", at=MON
        )
        await history.append(
            "telegram",
            "in",
            "Orion venue is now Lakeside",
            exchange="after",
            at=MON + timedelta(minutes=1),
        )
        await history.append(
            "telegram",
            "in",
            "Orion current question",
            exchange="current",
            at=MON + timedelta(minutes=2),
        )
        await history.append("telegram", "out", "Orion orphan", exchange="forgotten", at=MON)
    return history


@pytest.mark.integration
async def test_all_weeks_exact_reply_ranges_and_earliest(archive):
    tools = registry(archive)

    async def search(**args):
        return await tools.execute("memory_search", args)

    with use_scope(HOME), use_origin(owner_message({"message_ids": ["current"]})):
        result = await search(query="What did we decide about Orion?")
        assert (
            "relinked" not in result and "current question" not in result and "orphan" not in result
        )
        assert result.index("Cedar") < result.index("Lakeside")
        assert "Week of 14 Dec 2026" in result and "Week of 21 Dec 2026" in result
        assert "Aether: Book the room" in result and "23:59:00 IST" in result
        first = await search(
            query="When did I first mention Orion?", source="conversation", limit=1
        )
        assert "Cedar" in first and "Lakeside" not in first
        latest = await search(query="latest Orion", source="conversation", limit=1)
        assert "Cedar" not in latest and "Lakeside" in latest
        day = await search(start="2026-12-20", end="2026-12-20")
        assert "Cedar" in day and "Lakeside" not in day and "psql" not in day
        minute = await search(start="2026-12-21T00:00", end="2026-12-20T18:31:00Z")
        assert "psql" in minute and "Cedar" not in minute and "Lakeside" not in minute
        assert "Cedar" in await search(query='"psql -d acorn"', source="conversation")
        assert "Cedar" not in await search(query='"psql acorn"', source="conversation")


@pytest.mark.integration
async def test_no_scope_jobs_or_revoked_reads(archive):
    tools = registry(archive)
    args = {"source": "conversation", "query": "Orion"}
    with use_scope(HOME):
        assert (await tools.execute_outcome("memory_search", args)).status == "unavailable"
    with use_origin(owner_message()):
        for scope in (None, OTHER, RecallScope("whatsapp", "1", "test", "1", "1")):
            with use_scope(scope):
                assert "Cedar" not in await tools.execute("memory_search", args)
        with use_scope(HOME, AsyncMock(side_effect=[True, False])), pytest.raises(AccessChanged):
            await tools.execute("memory_search", args)


@pytest.mark.integration
async def test_cold_history_and_semantic_matches_still_require_the_scoped_row(archive, db):
    vectors = SimpleNamespace(
        enabled=True,
        search=AsyncMock(
            return_value=[
                SimpleNamespace(kind="chat_message", score=0.9, text="Orion venue is Cedar"),
                SimpleNamespace(kind="chat_message", score=0.99, text="unbound-marker"),
            ]
        ),
    )
    tools = registry(archive, vectors=vectors)
    with use_scope(HOME), use_origin(owner_message()):
        for i in range(265):
            await archive.append("telegram", "in", "Other topic", exchange=str(i))
        args = {"source": "conversation", "query": "location"}
        result = await tools.execute("memory_search", args)
        assert "Cedar" in result and "unbound-marker" not in result
        await db.execute("DELETE FROM chat_messages WHERE direction='in' AND created_at=$1", SUN)
        assert "Cedar" not in await tools.execute("memory_search", args)
        vectors.search.side_effect = OSError()
        assert "Lakeside" in await tools.execute("memory_search", dict(args, query="Orion"))
        for i in range(10):
            await archive.append("telegram", "in", "x " * 5000 + "needle", exchange=f"long-{i}")
        result = await tools.execute("memory_search", dict(args, query="needle", limit=500))
        assert len(result) <= RESULT_CHARS and "needle" in result


@pytest.mark.integration
async def test_agent_sees_historical_result_only_after_search(archive):
    provider = FakeProvider(
        [
            Turn(
                tool_calls=[
                    ToolCall("find", "memory__search", {"source": "conversation", "query": "Orion"})
                ]
            ),
            Turn(text="Found it."),
        ]
    )
    kit = LoopKit(provider, transcript=archive)
    register_native_tools(
        registry=kit.tools,
        transcript=archive,
        events=kit.events,
        entities=None,
        approvals=None,
        scheduler=None,
        surfaces=None,
        capture_box=None,
    )
    with use_scope(HOME):
        for n in range(16):
            await archive.append("telegram", "in", "Another topic", exchange=str(n))
    await kit.loop._turn([_msg("What venue did we discuss?")], [])
    assert "Cedar" not in repr(provider.calls[0][1])
    assert "Cedar" in repr(provider.calls[1][1])
    assert "Cedar" not in repr(kit.traces.created)


def test_owner_calendar_beats_model_arithmetic_and_time_only_has_no_keywords():
    tz = ZoneInfo("Asia/Kolkata")
    now = datetime(2026, 12, 27, 12, tzinfo=tz)
    proposed = {"query": "Orion", "start": "2026-12-20", "end": "2026-12-27"}
    aligned = align_chat_search(proposed, "What did we decide about Orion last week?", tz, now=now)
    parsed = TranscriptQuery.parse(aligned, tz)
    assert parsed.start.astimezone(tz).date() == date(2026, 12, 14)
    assert parsed.end.astimezone(tz).date() == date(2026, 12, 21)
    assert parsed.topic == "Orion"
    assert align_chat_search(proposed, "Find my Orion invoices last week", tz, now=now) == proposed
    proposed = {"query": "discussion", "start": "2026-12-21T17:45", "end": "2026-12-21T18:15"}
    assert "query" not in align_chat_search(
        proposed, "What were we talking about on December 21 between 5:45 and 6:15 PM?", tz, now=now
    )


@pytest.mark.integration
async def test_explicit_discussion_search_only_for_scoped_owner_pairs(archive):
    tools = registry(archive)
    args = {"source": "discussion", "query": "Orion"}
    with use_scope(HOME):
        assert (await tools.execute_outcome("memory_search", args)).is_error
        with use_origin(owner_message({"message_ids": ["current"]})):
            found = await tools.execute_outcome("memory_search", args)
            assert "Cedar" in found.message and "Lakeside" not in found.message
            assert "orphan" not in found.message and "relinked" not in found.message
            pairs = await tools.execute_outcome("memory_search", {**args, "episodes": True})
            assert (
                "Past exchanges" in pairs.message
                and "Cedar" in pairs.message
                and "acorn" in pairs.message
            )
            assert "orphan" not in pairs.message and "relinked" not in pairs.message
            assert (
                await tools.execute_outcome("memory_search", {"query": "Orion", "episodes": True})
            ).is_error
            assert (
                await tools.execute_outcome("memory_search", {**args, "end": "2026-01-01"})
            ).is_error
            assert (await tools.execute_outcome("memory_search", {**args, "event_id": 1})).is_error
