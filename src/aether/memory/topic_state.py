"""Private topic projections. All semantic hints nominate sources, never authorize actions."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from ..scope import require_access
from . import storage
from .commitment_focus import _fingerprint
from .crypto import CryptoError
from .discussions import _items
from .lexical import tokenize


def _vectors(text):
    # Bundled 256-bit word vectors. Never transmit private threads to an
    # embedding service just because a chat provider is available.
    try:
        words = dict.fromkeys(tokenize(text, stem=False))
        return [v for w in list(words)[:40] if (v := _fingerprint(w)) is not None]
    except (OSError, ValueError, EOFError):
        return []


def _similarity(query, terms):
    if not query or not terms:
        return 0
    best = min((a ^ b).bit_count() for a in query for b in terms)
    # Penalty for multiple comparisons, as in commitment focus.
    return max(0, 104 - (len(query) * len(terms) - 1).bit_length() - best)


def _aad(scope, token, last):
    return f"discussion_topics:state_enc:{scope.hex()}:{token.hex()}:{last}"


def _advance(state, turn, ident):
    """Preserve source identities before working memory drops the turn."""
    state.setdefault("start", ident)
    state["recent"] = [*state.get("recent", []), ident][-4:]
    state["count"] = state.get("count", 0) + 1
    if turn.files:
        state["file"] = ident
        # Rank only the owner question, never attachment text or model claims.
        state["terms"] = list(
            dict.fromkeys([*tokenize(turn.question[:500]), *state.get("terms", [])])
        )[:96]
        return
    note = turn.episode or {}
    if "goal" not in state:
        state.update(goal=turn.question[:220], goal_key=turn.key)
    state["latest"] = turn.question[:220]

    if _items(turn.answer, note.get("results")):
        state["list"] = ident
        state["filters"] = []
    elif note.get("exclude"):
        state["filters"] = [*state.get("filters", []), ident][-20:]
    if turn.clarification or note.get("open_question"):
        state.setdefault("pending", {})[turn.key] = ident
    for key in note.get("resolved", ()):
        state.get("pending", {}).pop(key, None)
    state["pending"] = dict(list(state.get("pending", {}).items())[-8:])
    if note.get("resolved"):
        state["answers"] = [*state.get("answers", []), ident][-8:]
    facts = state.setdefault("facts", [])
    for kind in ("decision", "constraint", "preference", "relationship", "correction"):
        if text := note.get(kind):
            if text not in turn.question:
                continue
            prior = note.get("replaces", []) if kind == "correction" else []
            if any(key == state["goal_key"] for key, _ in prior):
                state["goal"] = ""
            facts[:] = [f for f in facts if f[:2] not in prior and f[2] != text]
            facts.append([turn.key, kind, text, ident])
    state["facts"] = facts[-12:]
    # Bounded extractive summary, no generated claims or recursive re-summarization.
    state["summary"] = list(
        dict.fromkeys(filter(None, [state["goal"], *[f[2] for f in facts[-5:]], state["latest"]]))
    )
    terms = tokenize(" ".join([turn.question[:500], turn.answer[:500]]))
    state["terms"] = list(dict.fromkeys([*terms, *state.get("terms", [])]))[:96]
    state.pop("vectors", None)


def _sources(state):
    ids = {
        state["start"],
        *state["recent"],
        *state.get("filters", []),
        *state.get("answers", []),
        *state.get("pending", {}).values(),
    }
    ids.update(f[3] for f in state.get("facts", []))
    ids.update(state[k] for k in ("file", "list") if k in state)
    return ids


@dataclass(frozen=True, slots=True, repr=False)
class TopicMatch:
    sources: set[int]
    rank: tuple[int, int, int]
    summary: list[str]


class TopicStore:
    """One independently sealed topic per chat and root. Rebuildable from paired sources."""

    def __init__(self, pool, cipher):
        self.pool = pool
        self.cipher = cipher

    def decode(self, scope, token, row):
        return self.cipher.decrypt_json(row["state_enc"], aad=_aad(scope, token, row["last_id"]))

    async def record(self, conn, key, surface, delivery, root, opener):
        scope = self.cipher.blind_token("chat.scope", key)
        token = self.cipher.blind_token("chat.topic", key + root)
        # Serialize writers, including when no previous projection exists.
        await storage.lock_messages(conn)
        pair = await storage.bind_episode(conn, scope, token, delivery)
        if not pair or not (turn := opener(pair, key, surface)):
            return
        old = await storage.topic_state(conn, scope, token)
        if old and old["last_id"] < delivery:
            state = self.decode(scope, token, old)
            _advance(state, turn, delivery)
        else:
            # A delayed delivery or older upgraded source must not overwrite
            # later corrections. Rebuild in source order under the writer lock.
            state = {}
            for source in await storage.bound_pairs(conn, scope, token):
                if item := opener(source, key, surface):
                    _advance(state, item, source["id"])
                    delivery = source["id"]
        await storage.save_topic(
            conn,
            scope,
            token,
            delivery,
            self.cipher.encrypt_json(state, aad=_aad(scope, token, delivery)),
            self.cipher.key_id,
        )

    async def backfill(self, key, surface, scope, opener, after):
        rows = await storage.unindexed_pairs(self.pool, scope, after)
        for row in rows:
            await require_access()
            if turn := opener(row, key, surface):
                async with self.pool.acquire() as conn, conn.transaction():
                    await storage.guard_write(conn)
                    await self.record(conn, key, surface, row["id"], turn.root, opener)
        return rows[-1]["id"] if rows else after

    async def consolidate(self, scope):
        """A local, post-commit semantic pass; losing a race never restores old state."""
        for row in await storage.topic_page(self.pool, scope, 2**63 - 1, 16):
            token = row["topic_token"]
            try:
                state = self.decode(scope, token, row)
            except CryptoError:
                continue
            if "vectors" in state or not state.get("summary"):
                continue
            state["vectors"] = await asyncio.to_thread(_vectors, " ".join(state["summary"]))
            last = row["last_id"]
            blob = self.cipher.encrypt_json(state, aad=_aad(scope, token, last))
            await require_access()
            async with self.pool.acquire() as conn, conn.transaction():
                await storage.guard_write(conn)
                await storage.refresh_topic(conn, scope, token, last, blob, self.cipher.key_id)

    async def rank(self, scope, text, live):
        words = set(tokenize(text[:1000]))
        vectors = await asyncio.to_thread(_vectors, text[:600]) if words else []
        before = 2**63 - 1
        hits = []
        active = []
        deadline = asyncio.get_running_loop().time() + 0.8
        while asyncio.get_running_loop().time() < deadline and (
            rows := await storage.topic_page(self.pool, scope, before)
        ):
            await require_access()
            for row in rows:
                token = row["topic_token"]
                try:
                    state = self.decode(scope, token, row)
                except CryptoError:
                    continue
                direct = token in live
                overlap = len(words.intersection(state.get("terms", ())))
                sim = _similarity(vectors, state.get("vectors", ())) if not overlap else 0
                if direct or overlap or sim:
                    match = TopicMatch(
                        _sources(state), (overlap, sim, row["last_id"]), state.get("summary", [])
                    )
                    (active if direct else hits).append(match)
            hits = sorted(hits, key=lambda h: h.rank, reverse=True)[:6]
            before = rows[-1]["last_id"]
            if len(rows) < 128:
                break
        return active + hits
