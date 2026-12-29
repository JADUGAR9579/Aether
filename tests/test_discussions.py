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
