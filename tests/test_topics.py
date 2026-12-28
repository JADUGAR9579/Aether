"""Cross-app conversation tests. Synthetic records and no live provider."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fakes import FakeProvider, FakeTranscript
from test_agent_loop import LoopKit, _msg

from aether.llm.types import Turn
from aether.memory.indexes import IndexedEvent, MemoryIndex
from aether.memory.lexical import LexicalIndex
from aether.memory.pipeline import QueryPipeline
from aether.memory.topics import Topic, related_activity
from aether.memory.vectors import MemoryHit
from aether.scope import use_scope

NOW = datetime.now(UTC)
EARLIER = "My capstone presentation is tomorrow."
FOLLOWUP = "Am I missing anything?"


def event(key, source, title, *, people=(), meta=None, **fields):
    return IndexedEvent(
        key,
        source,
        "activity",
        NOW,
        1,
        True,
        payload={"title": title, **fields},
        meta=meta or {},
        entity_ids=people,
    )


def records():
    return [
        event(1, "calendar", "Capstone presentation", project="Atlas", people=(42,)),
        event(
            2,
            "gmail",
            "Bring the working prototype",
            project="Atlas",
            url="https://test.invalid/plan",
        ),
        event(3, "drive", "Presentation checklist", people=(42,)),
        event(4, "gmail", "Lamp refund due", people=(42,)),
        event(5, "drive", "Unrelated budget notes", url="https://test.invalid/plan"),
        event(6, "gmail", "Capstone presentation from another account", meta={"scope": "other"}),
        event(7, "whatsapp", "Capstone presentation in private conversation"),
    ]


def pipeline(rows, vectors=None):
    index = MemoryIndex()
    for row in rows:
        index.upsert(row)
    return QueryPipeline(index=index, lexical=LexicalIndex(), views=None, vectors=vectors)


def test_source_links_are_bounded_and_scoped():
    topic = Topic.for_turn(FOLLOWUP, previous=[EARLIER])
    assert EARLIER in topic.query
    assert not topic.matches("[Mail: A refund | from Capstone Presentation | 2026-01-01] Lamp")
    with use_scope(None):
        found = related_activity(topic, records())
    assert {r.id for r in found} == {1, 2, 3}
    assert EARLIER not in Topic.for_turn("What about flights?", previous=[EARLIER]).query
    assert EARLIER not in Topic.for_turn("Thanks!", previous=[EARLIER]).query
    assert (
        EARLIER
        not in Topic.for_turn("What is this?", quote="An older note", previous=[EARLIER]).query
    )
    assert not related_activity(topic, [records()[1]])  # no stale edge after deleting the seed


def test_exact_issue_reference_is_a_link_but_the_same_number_is_not():
    topic = Topic.for_turn("Any news on APP-742?")
    assert [
        r.id
        for r in related_activity(
            topic, [event(1, "github", "APP-742 fixed"), event(2, "gmail", "Payment 742")]
        )
    ] == [1]


@pytest.mark.parametrize("surface", ["telegram", "discord"])
async def test_followup_retrieves_linked_apps_without_embeddings(surface):
    transcript = FakeTranscript(
        [{"surface": surface, "direction": "in", "exchange": "previous", "text": EARLIER}]
    )
    provider = FakeProvider([Turn(text="Bring a working prototype.")])
    kit = LoopKit(provider, transcript=transcript, query_pipeline=pipeline(records()))
    kit.connector.name = surface
    getattr(kit.loop._config.messaging, surface).owner_id = 1
    message = replace(_msg(FOLLOWUP), surface=surface)
    await kit.loop._turn([message], [])
    context = "\n".join(m.text for m in provider.calls[0][1])
    assert "Bring the working prototype" in context and "Presentation checklist" in context
    assert (
        "Lamp refund" not in context
        and "another account" not in context
        and "budget notes" not in context
    )
    assert context.endswith(FOLLOWUP)


async def test_semantic_paraphrase_can_link_a_project_without_shared_words():
    vectors = AsyncMock()
    vectors.enabled = True
    vectors.embed_query.return_value = [1.0]
    vectors.search_vector.return_value = [
        MemoryHit(
            event_id=1,
            chunk_id=7,
            source="calendar",
            kind="activity",
            filename="",
            location="",
            text="Final evaluation",
            score=0.88,
            occurred_at=NOW,
        )
    ]
    rows = records()
    rows[0] = event(1, "calendar", "Final evaluation", project="Atlas")
    p = pipeline(rows, vectors)
    topic = Topic.for_turn(FOLLOWUP, previous=[EARLIER])
    with use_scope(None):
        result = await p.run(FOLLOWUP, topic=topic)
    vectors.embed_query.assert_awaited_once_with(topic.query)
    assert result.routing.text == FOLLOWUP
    assert "Final evaluation" in result.block and "working prototype" in result.block
    assert "Lamp refund" not in result.block


async def test_embedding_failure_falls_back_to_the_same_topic():
    vectors = AsyncMock()
    vectors.enabled = True
    vectors.embed_query.side_effect = TimeoutError
    p = pipeline(records(), vectors)
    with use_scope(None):
        result = await p.run(FOLLOWUP, topic=Topic.for_turn(FOLLOWUP, previous=[EARLIER]))
    assert "working prototype" in result.block
    assert "Lamp refund" not in result.block


async def test_lexical_and_vector_hits_keep_both_signals():
    from aether.memory.query import classify
    from aether.memory.retrieve import Candidate, Retriever

    retriever = Retriever(LexicalIndex(), MemoryIndex(), None, None)
    first = Candidate(1, "calendar", "activity", NOW, "Capstone", chunk_id=5)
    second = Candidate(
        1, "calendar", "activity", NOW, "Capstone", chunk_id=5, vector_similarity=0.91
    )
    result = retriever._fuse([[first], [second]], classify("Capstone"), NOW, set())
    assert len(result) == 1 and result[0].vector_similarity == 0.91


@pytest.mark.parametrize(
    ("query", "body"),
    [
        ("its video?", "You have a video interview with the HR team."),
        ("his last statement?", "Your last bank statement is available."),
        (
            "do we had any video of robot and students",
            "Newsletter: students present a SWASTIK robot.",
        ),
        ("what did the board decide about quantum computing?", "Computing newsletter"),
        ("What is the update on APP-742?", "APP-748 update and invoice 742"),
        ("invoice 8921", "Invoice 8920"),
    ],
)
async def test_weak_match_cannot_win_by_default_or_seed_more_evidence(query, body):
    from fakes import FakeVectorMemory
    from test_query_pipeline_loop import _pipeline

    for topic in (None, Topic.for_turn(query)):
        first = replace(event(1, "gmail", body, project="Atlas"), urgency=3, salience_score=10)
        p = _pipeline(
            (1, 1, body), events=[first, event(2, "drive", "Wrong linked project", project="Atlas")]
        )
        p._retriever._vectors = FakeVectorMemory(
            [MemoryHit(1, 1, "gmail", "mail", "", "", body, 0.54, NOW)]
        )
        with use_scope(None):
            result = await p.run(query, topic=topic)
        assert result.needs_abstain and not result.packed.event_ids
        assert body not in result.block and "Wrong linked project" not in result.block


async def test_vector_constraints_survive_a_high_cosine_and_small_selection_pool():
    from datetime import timedelta

    from fakes import FakeVectorMemory

    from aether.memory.retrieve import RetrievalConfig

    original = MemoryHit(
        1,
        1,
        "telegram",
        "shared_doc",
        "design.pdf",
        "page 2",
        "old design",
        0.75,
        NOW - timedelta(days=90),
    )
    others = [
        replace(
            original, chunk_id=i, event_id=i, score=0.99, text="new design", occurred_at=NOW, **bad
        )
        for i, bad in enumerate([{"location": "page 22"}, {"filename": "redesign.pdf"}], start=2)
    ]
    p = QueryPipeline(
        index=MemoryIndex(),
        lexical=LexicalIndex(),
        views=None,
        vectors=FakeVectorMemory([*others, original]),
        cfg=RetrievalConfig(select_pool=1),
    )
    result = await p.run("What does page 2 of design.pdf say?")
    assert result.packed.event_ids == [1] and "new design" not in result.block
    assert (await p.run("email about design")).needs_abstain


async def test_a_video_request_finds_real_media_not_similar_mail():
    from fakes import FakeVectorMemory

    from aether.memory.topics import relevant_vectors

    video = MemoryHit(
        1,
        1,
        "telegram",
        "shared_video",
        "demo.mp4",
        "",
        "Pune: students with their robot",
        0.76,
        NOW,
    )
    mail = replace(
        video,
        chunk_id=2,
        event_id=2,
        kind="mail",
        source="gmail",
        text="Newsletter: students with their robot",
        score=0.99,
    )
    other = replace(video, chunk_id=3, event_id=3, text="Mumbai students with a robot", score=0.98)
    query = "any video of Pune students and a robot?"
    hits = [mail, other, video]
    p = pipeline([], FakeVectorMemory(hits))
    assert (await p.run(query)).packed.event_ids == [1]
    assert relevant_vectors(hits, query) == [video]


async def test_single_semantic_result_can_be_rejected_without_expanding_its_project():
    from fakes import FakeVectorMemory

    from aether.memory.retrieve import RetrievalConfig, listwise_reranker

    model = FakeProvider([Turn(text='{"order":[],"rejected":[0]}')])
    vector = MemoryHit(1, 7, "calendar", "activity", "", "", "Final evaluation", 0.88, NOW)
    p = pipeline(
        [event(1, "calendar", "Final evaluation", project="Atlas"), records()[1]],
        FakeVectorMemory([vector]),
    )
    p._retriever._cfg = RetrievalConfig(rerank_enabled=True)
    p._retriever._reranker = listwise_reranker(model)
    with use_scope(None):
        result = await p.run(FOLLOWUP, topic=Topic.for_turn(FOLLOWUP, previous=[EARLIER]))
    assert result.needs_abstain and "prototype" not in result.block
    assert EARLIER in model.calls[0][1][0].text


async def test_specific_question_does_not_mix_in_an_unrelated_digest_or_fact():
    from datetime import timedelta
    from types import SimpleNamespace

    from test_views import _fact

    from aether.memory.summaries import day_key
    from aether.memory.views import Views

    summaries = AsyncMock()
    summaries.recent.return_value = [
        SimpleNamespace(
            source_event_ids=[1],
            kind="daily",
            text="Newsletter",
            period=day_key(NOW - timedelta(days=1)),
        ),
        SimpleNamespace(
            source_event_ids=[2],
            kind="daily",
            text="Earlier",
            period=day_key(NOW - timedelta(days=2)),
        ),
    ]
    index = MemoryIndex()
    for e in records()[:2]:
        index.upsert(e)
    views = Views(index)
    views.core_fact_items = AsyncMock(
        return_value=[_fact("invoice", "Payment Friday"), _fact("tone", "plain", type="rule")]
    )
    p = QueryPipeline(index=index, lexical=LexicalIndex(), views=views, summaries=summaries)
    result = await p.run("Anything about the robot video yesterday?", now=NOW)
    assert (
        result.needs_abstain and "Newsletter" not in result.block and "Payment" not in result.block
    )
    assert "plain" in result.block and not result.packed.chunks_by_event
    result = await p.run("What happened yesterday?", now=NOW)
    assert "Newsletter" in result.block and "Earlier" not in result.block


async def test_routed_and_fallback_search_agree_on_local_midnight():
    from zoneinfo import ZoneInfo

    from fakes import FakeVectorMemory

    from aether.memory.topics import relevant_vectors

    now = datetime(2026, 12, 27, 19, tzinfo=UTC)
    # UTC day is unchanged, but it is already the 28th in Kolkata.
    today = MemoryHit(1, 1, "gmail", "mail", "", "", "Orchid handbook", 0.84, now)
    yesterday = replace(today, event_id=2, chunk_id=2, occurred_at=now.replace(hour=18))
    query = "Orchid handbook yesterday"
    hits = [today, yesterday]
    p = pipeline([], FakeVectorMemory(hits))
    assert (await p.run(query, now=now)).packed.event_ids == [2]
    assert relevant_vectors(hits, query, now=now.astimezone(ZoneInfo("Asia/Kolkata"))) == [
        yesterday
    ]


def test_semantic_match_cannot_override_a_named_subject_or_custom_floor():
    from aether.memory.topics import relevant_vectors

    hit = MemoryHit(1, 1, "gmail", "mail", "", "", "The Mumbai exhibition", 0.85, NOW)
    assert not relevant_vectors([hit], "What happened in Pune?")
    assert not relevant_vectors([hit], "trade show", floor=0.9)
    assert relevant_vectors([hit], "trade show", floor=0.8) == [hit]


def test_request_for_mail_about_video_is_not_a_recording_lookup():
    from aether.memory.topics import relevant_vectors

    mail = MemoryHit(1, 1, "gmail", "mail", "", "", "Video interview", 0.94, NOW)
    video = replace(mail, kind="shared_video", source="telegram")
    other = replace(mail, text="Interview schedule")
    assert relevant_vectors([mail, video, other], "email about video interview") == [mail]
    assert not relevant_vectors([replace(video, text="Bank statement")], "his last statement?")


async def test_rejected_result_cannot_return_as_an_urgent_item():
    from fakes import FakeVectorMemory
    from test_views import _event

    from aether.memory.retrieve import RetrievalConfig, listwise_reranker
    from aether.memory.views import Views

    index = MemoryIndex()
    index.upsert(_event(1, summary="Atlas presentation", urgency=2, occurred_at=NOW))
    index.upsert(_event(2, summary="Atlas presentation", urgency=2, occurred_at=NOW))
    model = FakeProvider([Turn(text='{"order":[],"rejected":[0,1]}')])
    p = QueryPipeline(
        index=index,
        lexical=LexicalIndex(),
        views=Views(index),
        vectors=FakeVectorMemory(
            [
                MemoryHit(i, i, "gmail", "mail", "", "", "Atlas presentation", 0.9, NOW)
                for i in [1, 2]
            ]
        ),
        cfg=RetrievalConfig(rerank_enabled=True),
        reranker=listwise_reranker(model),
    )
    with use_scope(None):
        result = await p.run("Anything urgent about Atlas presentation?", now=NOW)
    assert model.calls and result.needs_abstain and not result.packed.event_ids
