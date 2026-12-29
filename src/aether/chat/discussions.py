"""Private, rebuildable discussion index. Only row IDs and process-local hashes
survive indexing; no text, file contents, embedding service or cross-chat search.
Every candidate is re-opened from its scoped source rows before model selection.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from ..memory.crypto import CryptoError
from ..memory.lexical import tokenize
from ..memory.storage import discussion_rows
from ..scope import current_scope, require_access, whatsapp_history_key

log = logging.getLogger(__name__)


def _terms(text):
    return frozenset(map(hash, tokenize(text[:4000])[:96]))


@dataclass(frozen=True, slots=True)
class _Hint:
    row: int
    root: int
    words: frozenset
    file: bool
    update: bool
    listing: bool


class DiscussionIndex:
    """One bounded working index per active transcript. A cold start rebuilds it."""

    def __init__(self, pool, cipher):
        self.pool = pool
        self.cipher = cipher
        self.lock = asyncio.Lock()
        self.home = None
        self.hints = []
        self.last = 0
        self.task = None

    def _open(self, row, key, surface):
        def decrypt(blob, ident):
            return self.cipher.decrypt_json(blob, aad=f"chat_messages:payload_enc:{ident}")

        try:
            data = decrypt(row["payload_enc"], row["id"])
            exchange = data.get("exchange")
            if not exchange or data.get("scope") != key or data.get("surface") != surface:
                return None
            thread = data.get("thread", {})
            if thread.get("failed"):
                return None
            if focus := data.get("file_focus"):
                if surface != "whatsapp":
                    return None
                question = focus["question"]
                files = focus["files"]
                thread = focus
            else:
                if not row["request_id"]:
                    return None
                request = decrypt(row["request_enc"], row["request_id"])
                if (
                    request.get("scope") != key
                    or request.get("surface") != surface
                    or request.get("exchange") != exchange
                ):
                    return None
                question = request["text"]
                files = data.get("files", ())
            # Local import keeps the history/search module independent at startup.
            from ..memory.conversation import ExchangeRef

            return ExchangeRef(
                exchange,
                question[:1200],
                thread.get("subject", ""),
                tuple(files),
                answer="" if files else data["text"][:3200],
                clarification=bool(thread.get("clarification")),
                episode=thread.get("episode"),
                archived=True,
            )
        except (CryptoError, KeyError, ValueError, TypeError):
            return None

    def _summarize(self, rows, key, surface):
        hints = []
        for row in rows:
            if turn := self._open(row, key, surface):
                hints.append(
                    _Hint(
                        row["id"],
                        hash(turn.root),
                        _terms(turn.question + " " + turn.answer),
                        bool(turn.files),
                        bool(turn.episode or turn.clarification),
                        bool(turn.episode and turn.episode.get("results")),
                    )
                )
        return hints

    async def _refresh(self, key, surface, token):
        if token != self.home:
            self.home = token
            self.hints = []
            self.last = 0
        rows = await discussion_rows(self.pool, token, after=self.last)
        if rows:
            hints = await asyncio.to_thread(self._summarize, list(reversed(rows)), key, surface)
            self.hints = (self.hints + hints)[-2048:]
            self.last = rows[0]["id"]

    def maintain(self, key, surface):
        """Warm after commit. No calls to models or tools; foreground fills any gap."""
        if not key or (self.task and not self.task.done()):
            return

        async def work():
            try:
                async with self.lock:
                    await self._refresh(key, surface, self.cipher.blind_token("chat.scope", key))
            except Exception:
                log.warning("Discussion index will be refreshed on demand.")

        self.task = asyncio.create_task(work(), name="discussion-index")

    async def recall(self, text, live):
        scope = current_scope()
        if not scope:
            return []
        key = whatsapp_history_key() if scope.surface == "whatsapp" else scope.key
        if not key:
            return []
        token = self.cipher.blind_token("chat.scope", key)
        await require_access()
        async with self.lock:
            await self._refresh(key, scope.surface, token)
            hints = self.hints
        await require_access()
        if not hints:
            return []
        words = _terms(text)
        roots = {hash(turn.root) for turn in live}
        # Include past files even when the first request had no descriptive
        # words. Their actual match is computed only against current uploads.
        ranked = sorted(hints, key=lambda h: (len(h.words & words), h.row), reverse=True)
        roots.update(list(dict.fromkeys(h.root for h in ranked if h.words & words))[:6])
        roots.update(list(dict.fromkeys(h.root for h in reversed(hints) if h.file))[:16])
        roots.update(h.root for h in hints[-8:])
        selected = set()
        for root in roots:
            group = [h for h in hints if h.root == root]
            matches = [h for h in group if h.words & words]
            if matches:
                selected.add(max(matches, key=lambda h: (len(h.words & words), h.row)).row)
            selected.update(
                h.row
                for h in group[:1]
                + [h for h in group if h.listing][-1:]
                + [h for h in group if h.update][-12:]
                + group[-4:]
            )
        rows = await discussion_rows(self.pool, token, selected=list(selected))
        await require_access()
        known = {t.key for t in live}
        return [
            t for row in rows if (t := self._open(row, key, scope.surface)) and t.key not in known
        ]

    async def search(self, text, *, exclude, limit):
        """Read matched topics, never private file turns or general unscoped notes."""
        from ..memory.conversation import Conversation

        words = _terms(text)
        if not words:
            return ""
        groups = {}
        for turn in await self.recall(text, ()):
            if turn.key not in exclude and not turn.files:
                groups.setdefault(turn.root, []).append(turn)
        ranked = []
        for turns in groups.values():
            matched = set()
            for turn in turns:
                matched.update(words & _terms(turn.question + " " + turn.answer))
            if matched:
                ranked.append((len(matched), Conversation(tuple(turns))))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return "\n".join(topic.notes() for _, topic in ranked[: max(1, min(limit, 4))])[:6000]
