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
