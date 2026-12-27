"""Contact files remain bound to their message even when returned across apps."""

import base64
import secrets
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fakes import FakeProvider, FakeRegistry, FakeSurfaceConnector
from test_agent_loop import LoopKit
from test_native_tools import NativeKit

from aether.config import AppConfig, ContactRule
from aether.connectors.attachments import AttachmentProcessor
from aether.connectors.base import Attachment, InboundMessage
from aether.llm.types import Turn
from aether.media.store import MediaStore
from aether.memory.crypto import Cipher
from aether.memory.events import EventStore
from aether.origin import owner_message, use_origin
from aether.providers.google import _get_summary
from aether.providers.types import PollResult
from aether.scope import use_scope


@pytest.mark.integration
@pytest.mark.parametrize("source", ["telegram", "discord"])
async def test_contact_files_return_to_requester_only(db, source):
    config = AppConfig()
    config.messaging.discord.owner_id = 1
    rules = getattr(config.contacts, source).allowlist
    rules.append(ContactRule(platform=source, handle="@friend"))
    cipher = Cipher(secrets.token_bytes(32))
    events = EventStore(db, cipher, None, config.contacts)
    media = MediaStore(db, cipher, config.media)
    eyes = FakeProvider([Turn(text="Revised count: 26")])
    processor = AttachmentProcessor(FakeRegistry(eyes), events, media=media)
    kit = LoopKit(None, config=config, attachments=processor)
    kit.connector.name = source
    kit.loop._events = events
    data = b"\xff\xd8\xfffixture"
    load = AsyncMock(return_value=[Attachment("image", "estimate.jpg", "image/jpeg", data)])
    message = InboundMessage(
        source, "@friend", "blue project", "2", actor_id=2, message_id="a", load_files=load
    )
    await kit.loop.handle_inbound(replace(message, handle="@stranger"))
    await kit.loop._tick()
    load.assert_not_awaited()
    await kit.loop.handle_inbound(message)
    await kit.loop._tick()
    load.assert_awaited_once()
    assert "blue project" in eyes.calls[0][1][-1].text
    await kit.loop.handle_inbound(
        replace(message, message_id="b", reply_to_id="a", text="seven units", load_files=None)
    )
    await kit.loop._tick()
    assert not kit.connector.sent
    parents = [e async for e in events.contact_messages()]
    followup, parent = parents
    mid = parent.meta["files"][0]["media_id"]
    assert not await media.get(mid) and not await media.recent()
    assert (await media.put(data, origin="generated")).media_id != mid
    fanout = kit.loop._surfaces
    fanout.send_to_user = AsyncMock(return_value={"telegram": "ok"})
    tools = NativeKit(events=events, media=media, surfaces=fanout)
    params = {"media_id": mid, "event_id": parent.id, "text": "Here it is"}
    dest = "discord" if source == "telegram" else "telegram"
    endpoint = FakeSurfaceConnector(dest)
    endpoint.approval_destination = [1, "1"]
    getattr(config.messaging, dest).enabled = True
    fanout.add_connectors([endpoint])
    with use_scope(fanout.endpoint(endpoint)), use_origin(owner_message({"surface": dest})):
        hit = await tools.run("find_media", {"match": "friend blue seven"})
        assert "Revised count: 26" in hit and "Direct reply context: seven units" in hit
        await tools.run("share_media", {**params, "event_id": followup.id})
        fanout.send_to_user.assert_not_awaited()
        await tools.run("share_media", params)
        assert fanout.send_to_user.await_args.kwargs["attachment"].data == data
        assert fanout.send_to_user.await_args.kwargs["only"] == {dest}
        rules.clear()
        assert "Revised count" not in await tools.run("find_media", {"match": "blue"})
        await tools.run("share_media", params)
        fanout.send_to_user.assert_awaited_once()


async def test_mail_attachments_wait_for_sender_filter():
    config = AppConfig()
    config.contacts.gmail.allowlist.append(
        ContactRule(platform="email", handle="friend@example.org")
    )
    ctx = SimpleNamespace(
        mail_files={},
        json=AsyncMock(
            side_effect=[
                {
                    "id": "m",
                    "payload": {
                        "headers": [{"name": "From", "value": "friend@example.org"}],
                        "parts": [
                            {
                                "filename": "a.txt",
                                "mimeType": "text/plain",
                                "body": {"attachmentId": "file", "size": 4},
                            },
                            {
                                "mimeType": "text/plain",
                                "body": {"data": base64.urlsafe_b64encode(b"for seven").decode()},
                            },
                        ],
                    },
                },
                {"data": base64.urlsafe_b64encode(b"blue").decode(), "size": 4},
            ]
        ),
    )
    mail = await _get_summary(ctx, "m", full=True)
    assert mail["body"] == "for seven" and "file" not in str(mail)
    ctx.json.assert_awaited_once()
    kit = LoopKit(None, config=config, attachments=AttachmentProcessor(FakeRegistry(None), None))
    result = PollResult(
        "gmail", "gmail__list_messages", {"data": {"messages": [mail]}}, mail_files=ctx.mail_files
    )
    await kit.loop._consume_poll_result(
        replace(
            result, payload={"data": {"messages": [{**mail, "sender": "unlisted@example.org"}]}}
        )
    )
    ctx.json.assert_awaited_once()
    await kit.loop._consume_poll_result(result)
    assert ctx.json.await_count == 2
    assert kit.events.ingest_calls[-1]["meta"]["files"][0]["description"] == "blue"
