"""Owner uploads remain scoped and useful without a vector provider."""

from dataclasses import replace

import pytest
from fakes import FakeRegistry
from test_memory_control import _world

from aether.config import AppConfig
from aether.connectors.attachments import AttachmentProcessor
from aether.connectors.base import Attachment, InboundMessage
from aether.media.store import MediaStore
from aether.memory.indexes import MemoryIndex
from aether.memory.uploads import upload_context
from aether.scope import RecallScope, use_scope

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("channel", ["telegram", "discord"])
async def test_stored_upload_gate_after_restart(db, channel):
    world = await _world(db)
    events = world.events
    events._indexer = None
    media = MediaStore(db, events._cipher, AppConfig().media)
    processor = AttachmentProcessor(FakeRegistry(None), events, media=media)
    scope = RecallScope(channel, "me", "account", "chat", "1")
    question = InboundMessage(
        channel, "owner", "Which day for Alexandra?", "chat", message_id="later", scope=scope
    )
    with use_scope(scope):
        for key, day in [("old", "Thursday"), ("new", "Monday")]:
            item = Attachment("doc", key + ".txt", "text/plain", f"Alexandra: {day}".encode())
            message = replace(question, attachments=(item,), message_id=key, text="Schedule")
            (result,) = await processor.process(message)
            assert result.ingested.stored
            prompt = await upload_context(events, message)
            assert day in prompt
        index = MemoryIndex()
        await index.rebuild(db, events._cipher)
        events._index = index
        saved = await upload_context(events, replace(question, reply_to_id="old"))
        assert "Thursday" in saved and "Monday" not in saved
        assert channel in saved and "old.txt" in saved
        assert not await upload_context(
            events, replace(question, text="New subject, tomorrow’s weather in Berlin")
        )
        assert not await upload_context(events, replace(question, memory_revision=3))
    other = replace(scope, conversation="elsewhere")
    with use_scope(other):
        assert not await upload_context(events, replace(question, scope=other, text="find old.txt"))
    await world.control.forget_event(result.ingested.event_id)
    await index.rebuild(db, events._cipher)
    with use_scope(scope):
        assert not await upload_context(events, replace(question, reply_to_id="new"))
        assert "Thursday" in await upload_context(events, question)
