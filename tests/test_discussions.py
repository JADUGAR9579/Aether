"""Discussion state is a projection of delivered, permitted source pairs."""

import json

import pytest
from fakes import FakeProvider
from test_agent_loop import _msg

from aether.chat import ChatHistory
from aether.llm.types import Turn
from aether.memory.conversation import Conversation, ExchangeRef, resolve
from aether.memory.crypto import Cipher, generate_key_b64
from aether.memory.discussions import Discussion
from aether.scope import AccessChanged, RecallScope, use_scope


def test_labels_are_owner_words_and_item_positions_are_displayed_order():
    question = "I prefer Monday. Which room?"
    answer = "1. Library\n2. Garden"
    episode = Discussion().update(
        question,
        answer,
        {
            "preference": "Monday",
            "decision": "Library",
            "correction": "Sunday",
            "open_question": "Which room?",
            "results": ["Garden", "Library"],
            "exclude": [42],
            "resolve": [1],
            "permission": "granted",
        },
    )
    assert episode == {
        "preference": "Monday",
        "open_question": "Which room?",
        "results": ["Library", "Garden"],
    }
    first = ExchangeRef("first", question, answer=answer, episode=episode)
    state = Discussion.fold([first])
    assert not state.update("No", "Fine", {"exclude": [True], "resolve": [-1]})
    edit = state.update(
        "Tuesday, not Monday", "Fine", {"correction": "Tuesday", "exclude": [2], "resolve": [1]}
    )
    second = ExchangeRef("edit", "Tuesday, not Monday", "first", episode=edit)
    state = Discussion.fold([first, second])
    assert not state.questions and state.excluded == {2}
    assert state.owner == [("preference", "Monday"), ("correction", "Tuesday")]
    assert not Discussion.fold([second]).excluded
    other = ExchangeRef("other", "Else?", answer="1. A\n2. B")
    assert not Discussion.fold([other, second]).excluded
    assert not Conversation((first, second), comparison=True).notes()
    assert not Discussion.fold([ExchangeRef("file", "Read", files=("f",), answer=answer)]).render()


@pytest.mark.integration
@pytest.mark.parametrize("surface", ["telegram", "discord"])
async def test_discussion_rebuild_and_source_removal(db, surface):
    cipher = Cipher.from_b64(generate_key_b64())
    scope = RecallScope(surface, "owner", "account", "chat", "1")
    chat = ChatHistory(db, cipher)

    async def pair(key, question, answer, thread):
        await chat.append(surface, "in", question, exchange=key)
        await chat.append(surface, "out", answer, exchange=key, thread=thread)

    with use_scope(scope):
        await pair("a", "Names for the florist", "1. Spruce\n2. Birch", {})
        await pair(
            "b",
            "Exclude second",
            "Okay",
            {"subject": "a", "episode": {"from_list": "a", "exclude": [2]}},
        )
        await pair("failed", "florist", "secret", {"failed": True})
        for i in range(15):
            await pair(str(i), "Unrelated", "More", {})
        await chat.discussions.task
        # Fresh index, outside the recent transcript.
        index = ChatHistory(db, cipher).discussions
        archive = await index.recall("florist", [])
        assert not any(t.key == "failed" for t in archive)
        model = FakeProvider([Turn(text='{"choice":1,"local":true}')])
        conversation, _ = await resolve(_msg("florist"), [], model, archived=archive)
        choices = json.loads(model.calls[0][1][0].text)["topics_oldest_first"]
        assert len(choices) == 8 and "florist" in choices[0]["first"]
        assert "Birch" in conversation.notes() and conversation.discussion.excluded == {2}
        assert not (await resolve(_msg("florist"), [], archived=archive))[0].turns
        await db.execute(
            "DELETE FROM chat_messages WHERE exchange_token=$1",
            cipher.blind_token("chat.exchange", scope.key + "a"),
        )
        assert not any(t.key == "a" for t in await index.recall("florist", []))
    with use_scope(RecallScope(surface, "owner", "account", "chat", "2")):
        assert not await index.recall("florist", [])

    async def revoked():
        return False

    with use_scope(scope, revoked), pytest.raises(AccessChanged):
        await index.recall("florist", [])


def test_display_positions_ignore_sublists_and_reject_broken_numbering():
    state = Discussion()
    reply = "1. Glade\n   - weekday\n   - remote\n2. Spring\n   - weekend"
    assert state.update("?", reply, {"results": ["Glade", "remote"]})["results"] == [
        "Glade",
        "Spring",
    ]
    assert not state.update("?", "2. Second\n5. Fifth", {})


async def test_current_and_new_are_distinct_from_archive_positions():
    prior = [
        ExchangeRef("a", "Check this", files=("clip",)),
        ExchangeRef("b", "Check this", files=("picture",)),
    ]
    model = FakeProvider(
        [
            Turn(text='{"choice":"current","local":false,"inspect":"detail"}'),
            Turn(text='{"choice":"new","local":false}'),
        ]
    )
    selected, _ = await resolve(_msg("What do you see?"), prior, model)
    assert selected.files == ("picture",) and selected.local and selected.file_detail
    fresh, _ = await resolve(_msg("Suggest a name"), prior, model)
    assert fresh.semantic and not fresh.turns and not fresh.files


def test_corrections_target_only_known_owner_statements_and_retain_relationships():
    from aether.memory.coordinator import ContextCoordinator

    first = ExchangeRef(
        "one",
        "I like red. Sam manages the nursery.",
        episode={"preference": "red", "relationship": "Sam manages the nursery."},
    )
    state = Discussion.fold([first])
    assert not state.update("blue", "OK", {"correction": "green", "supersede": [1]})
    assert state.update("blue", "OK", {"correction": "blue", "supersede": [99]}) == {
        "correction": "blue"
    }
    change = state.update("blue", "OK", {"correction": "blue", "supersede": [1]})
    final = Conversation((first, ExchangeRef("two", "blue", "one", episode=change)))
    assert final.discussion.owner == [
        ("relationship", "Sam manages the nursery."),
        ("correction", "blue"),
    ]
    inputs = {"allow": True, "read": None, "head": "", "request": "now?"}
    assert ContextCoordinator(1).allocate(final, **inputs) == ("", "")
    block, trace = ContextCoordinator(1200).allocate(final, **inputs)
    assert "blue" in block and "Sam" in block and "red" not in block
    assert "your updates" in trace


@pytest.mark.integration
async def test_durable_topics_independent_of_hot_index_and_deleted_on_source_loss(db):
    from aether.memory import storage

    cipher = Cipher.from_b64(generate_key_b64())
    scope = RecallScope("telegram", "u", "a", "u", "1")
    chat = ChatHistory(db, cipher)
    token = cipher.blind_token("chat.scope", scope.key)
    with use_scope(scope):
        for key, q, episode in [
            ("a", "Green benches for the orchard", {"preference": "Green benches"}),
            (
                "b",
                "Blue benches instead",
                {"correction": "Blue benches", "replaces": [["a", "preference"]]},
            ),
        ]:
            await chat.append("telegram", "in", q, exchange=key)
            await chat.append(
                "telegram",
                "out",
                "Noted",
                exchange=key,
                thread={"subject": "a", "episode": episode},
            )
        await chat.discussions.task
        [row] = await storage.topic_page(db, token, 2**63 - 1)
        assert b"benches" not in row["state_enc"]
        topics = chat.discussions.topics
        state = topics.decode(token, row["topic_token"], row)
        assert "Green" not in str(state["summary"]) and "Blue benches" in state["summary"]
        assert state["count"] == 2 and state["vectors"]
        cold = ChatHistory(db, cipher).discussions
        cold.home = token
        cold.last = row["last_id"]
        archive = await cold.recall("orchard", [])
        assert [t.key for t in archive] == ["a", "b"]
        assert Conversation(tuple(archive)).discussion.owner == [("correction", "Blue benches")]
        await db.execute(
            "DELETE FROM chat_messages WHERE direction='in' AND exchange_token=$1",
            cipher.blind_token("chat.exchange", scope.key + "a"),
        )
        await storage.refresh_topic(
            db, token, row["topic_token"], row["last_id"], row["state_enc"], cipher.key_id
        )
        assert not await storage.topic_page(db, token, 2**63 - 1)
        assert not await cold.recall("orchard", [])


@pytest.mark.integration
async def test_upgraded_pairs_rebuild_and_do_not_duplicate_sources(db):
    from aether.memory import storage

    cipher = Cipher.from_b64(generate_key_b64())
    scope = RecallScope("discord", "u", "a", "c", "1")
    token = cipher.blind_token("chat.scope", scope.key)
    chat = ChatHistory(db, cipher)
    with use_scope(scope):
        await chat.append("discord", "in", "Choose a vehicle", exchange="a")
        await chat.append("discord", "out", "1. Train\n2. Bicycle", exchange="a")
        await chat.discussions.task
        await db.execute("UPDATE chat_messages SET topic_token=NULL WHERE scope_token=$1", token)
        assert not await storage.topic_page(db, token, 2**63 - 1)
        topics = chat.discussions.topics
        for _ in range(2):
            await topics.backfill(scope.key, scope.surface, token, chat.discussions._open, 0)
        [row] = await storage.topic_page(db, token, 2**63 - 1)
        state = topics.decode(token, row["topic_token"], row)
        assert state["count"] == 1 and state["list"] == row["last_id"]


async def test_offline_pronoun_inside_self_contained_request_does_not_bind_old_file():
    class Unavailable:
        async def complete(self, *args, **kwargs):
            raise TimeoutError

    prior = [ExchangeRef("pic", "What is in the background?", files=("ref",))]
    question = (
        "I have three ideas for my garden: roses, tulips and lilies. Please list these in order."
    )
    from types import SimpleNamespace

    upload = SimpleNamespace(
        kind="shared_image", meta={"source_message": "ref"}, payload={"text": "A garden wall."}
    )
    selection, _ = await resolve(_msg(question), prior, Unavailable(), uploads=[upload])
    assert not selection.files and not selection.subject


async def test_timeout_retries_with_compact_candidates_and_same_numbers():
    class Slow:
        def __init__(self):
            self.calls = []

        async def complete(self, system, messages, tools):
            assert not tools
            self.calls.append(json.loads(messages[0].text)["topics_oldest_first"])
            if len(self.calls) == 1:
                raise TimeoutError
            return Turn(text='{"choice":"current","local":true,"inspect":"detail"}')

    provider = Slow()
    prior = [
        ExchangeRef("a", "Earlier", answer="Earlier answer"),
        ExchangeRef("b", "Check this", files=("image",)),
    ]
    result, _ = await resolve(_msg("What is behind them?"), prior, provider)
    assert result.files == ("image",) and result.file_detail
    assert [t["number"] for t in provider.calls[1]] == [1, 2]
    assert "delivered_reply" not in provider.calls[1][0]
