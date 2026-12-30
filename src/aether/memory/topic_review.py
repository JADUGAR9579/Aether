"""Review a private topic before deliberately creating a separate panel objective."""

from ..scope import AccessChanged, in_model_context
from . import handoffs, storage
from .coordinator import ContextCoordinator
from .crypto import CryptoError
from .methods import safe
from .topic_state import TopicStore


def _scopes(store, rev):
    if store.endpoints:
        for name, (scope, session) in store.endpoints().items():
            if scope.surface == name and session and scope.work_key and name in handoffs.NAMES:
                key = scope.history_key(rev)
                yield name, store.cipher.blind_token("chat.scope", key), session


async def candidates(store, conn, rev, prefs):
    if not store.enabled or not rev or not prefs.allows("handoff") or in_model_context():
        raise AccessChanged
    topics = TopicStore(store.access.pool, store.cipher)
    bindings = list(_scopes(store, rev))
    for name, scope, session in bindings:
        for row in await storage.topic_page(conn, scope, 2**63 - 1, 16):
            token = row["topic_token"]
            try:
                state = topics.decode(scope, token, row)
            except CryptoError:
                continue
            if "file" in state or state.get("count", 0) < 2 and not state.get("facts"):
                continue
            text = ContextCoordinator.projection(state)
            if not text or not safe([text]):
                continue
            last = row["last_id"]
            review = store.cipher.blind_token(
                "topic.preview", f"{rev}:{session}:{scope.hex()}:{token.hex()}:{last}"
            ).hex()
            if bindings != list(_scopes(store, rev)):
                raise AccessChanged
            yield (
                {"plain": handoffs.NAMES[name], "text": text, "review": review},
                {"access": rev, "scope": scope.hex(), "topic": token.hex(), "last": last},
            )


async def preview(store):
    rev, prefs = await store.access.read()
    choices = [item async for item, _ in candidates(store, store.access.pool, rev, prefs)]
    if not await store.access.current(rev):
        raise AccessChanged
    return {"choices": choices, "access_revision": rev}


async def confirm(store, conn, rev, prefs, review):
    await storage.lock_messages(conn)
    async for item, ref in candidates(store, conn, rev, prefs):
        if item["review"] == review:
            return ref
    raise AccessChanged


async def changed(store, conn, rev, ref):
    """No chat text, vectors or summary ever enter a worker."""
    if not ref or ref["access"] != rev:
        return None
    for _, scope, _ in _scopes(store, rev):
        if scope.hex() == ref["scope"]:
            last = await storage.topic_version(conn, scope, bytes.fromhex(ref["topic"]))
            if last and last > ref["last"]:
                return last
    return None
