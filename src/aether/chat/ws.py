"""Encrypted conversation history for connected apps."""

from __future__ import annotations

import asyncio
import base64
import logging
import math
from datetime import datetime
from typing import Any

import asyncpg

from ..llm.embeddings import Embedder, pack_vector, unpack_vector, vector_norm
from ..memory.crypto import Cipher, CryptoError
from ..memory.storage import guard_write, lock_messages
from ..scope import (
    AccessChanged,
    current_scope,
    eligible,
    require_access,
    scope_key,
    upload_scope,
    whatsapp_history_key,
)
from .discussions import DiscussionIndex
from .search import TranscriptQuery


class ChatHistory:
    """The chat transcript, encrypted at rest like everything personal."""

    def __init__(
        self, pool: asyncpg.Pool, cipher: Cipher, *, embedder: Embedder | None = None
    ) -> None:
        self._pool = pool
        self._cipher = cipher
        self._embedder = embedder
        self.discussions = DiscussionIndex(pool, cipher)

    async def _embed(self, text, task):
        # Never publish private chat to the general event or vector indexes.
        if not self._embedder:
            return None
        await require_access()
        try:
            async with asyncio.timeout(2):
                (vector,) = await self._embedder.embed([text[:4000]], task=task)
                norm = vector_norm(vector)
                if norm and math.isfinite(norm):
                    return [x / norm for x in vector]
        except AccessChanged:
            raise
        except Exception:
            pass  # Keyword search does not depend on the embedding provider.
        return None

    async def save_whatsapp(
        self, message, answer: str, *, subject="", clarification=False, episode=None
    ) -> None:
        """Only an ordinary, delivered owner exchange. Commit both halves together."""
        key = whatsapp_history_key()
        if (
            not key
            or message.scope != current_scope()
            or not message.message_id
            or message.forwarded
            or message.reply_to_id
            or message.attachments
            or not message.text.strip()
            or not answer.strip()
        ):
            return
        vector = await self._embed(message.text, "document")
        extra = {}
        if vector:
            extra = {
                "model": self._embedder.model,
                "vector": base64.b64encode(pack_vector(vector)).decode("ascii"),
            }
        await require_access()
        async with self._pool.acquire() as conn, conn.transaction():
            await guard_write(conn)
            await lock_messages(conn)
            await self._insert(
                conn,
                "whatsapp",
                "in",
                message.text,
                key,
                message.message_id,
                message.sent_at,
                extra,
            )
            thread = {"subject": subject, "clarification": clarification}
            if episode:
                thread["episode"] = episode
            await self._insert(
                conn, "whatsapp", "out", answer, key, message.message_id, None, {"thread": thread}
            )

        self.discussions.maintain(key, "whatsapp")

    async def save_whatsapp_focus(self, message, exchange):
        """One delivered file turn. No searchable text, quote, receipt or generated answer."""
        key = whatsapp_history_key()
        if (
            not key
            or message.scope != current_scope()
            or message.forwarded
            or not message.message_id
            or message.message_id != exchange.request_id
            or not exchange.file_refs
            or not all(exchange.file_refs)
        ):
            return
        await require_access()
        with upload_scope():
            file_scope = scope_key()
        async with self._pool.acquire() as conn, conn.transaction():
            await guard_write(conn)
            await lock_messages(conn)
            # A panel deletion may have cleared the window while we waited.
            if exchange not in message.connector.sync.dialogue:
                return
            await self._insert(
                conn,
                "whatsapp",
                "out",
                "",
                key,
                message.message_id,
                None,
                {
                    "file_focus": {
                        "file_scope": file_scope,
                        "question": exchange.question,
                        "files": exchange.file_refs,
                        "subject": exchange.subject,
                        "clarification": exchange.clarification,
                    }
                },
            )

        self.discussions.maintain(key, "whatsapp")

    async def whatsapp_window(self):
        """Recent eligible owner pairs for reference resolution, never generic history."""
        key = whatsapp_history_key()
        if not key:
            return []
        await require_access()
        rows = await self._pool.fetch(
            "SELECT id, direction, payload_enc FROM chat_messages WHERE scope_token=$1 "
            "ORDER BY id DESC LIMIT 16",
            self._cipher.blind_token("chat.scope", key),
        )
        await require_access()
        result = []
        for row in reversed(rows):
            try:
                data = self._cipher.decrypt_json(
                    row["payload_enc"], aad=f"chat_messages:payload_enc:{row['id']}"
                )
            except CryptoError:
                continue
            if data.get("surface") != "whatsapp" or data.get("scope") != key:
                continue
            if focus := data.get("file_focus"):
                # Reconstruct only for the private resolver. The empty stored text
                # keeps these out of transcript search, including date-only scans.
                exchange = data["exchange"]
                result.extend(
                    (
                        {"direction": "in", "exchange": exchange, "text": focus["question"]},
                        {
                            "direction": "out",
                            "exchange": exchange,
                            "text": "",
                            "file_refs": tuple(focus["files"]),
                            "subject": focus["subject"],
                            "clarification": focus["clarification"],
                        },
                    )
                )
                continue
            thread = data.get("thread", {})
            result.append(
                {
                    "direction": row["direction"],
                    "text": data["text"],
                    "exchange": data.get("exchange", ""),
                    "subject": thread.get("subject", ""),
                    "clarification": bool(thread.get("clarification")),
                    **({"episode": thread["episode"]} if thread.get("episode") else {}),
                }
            )
        return result

    async def append(
        self,
        surface: str,
        direction: str,
        text: str,
        *,
        exchange: str = "",
        file_refs: tuple[str, ...] = (),
        thread: dict | None = None,
        at: datetime | None = None,
    ) -> None:
        scope = current_scope()
        if surface == "whatsapp" or (scope and surface != scope.surface):
            return
        key = scope_key()
        exchange = exchange if key else ""
        async with self._pool.acquire() as conn, conn.transaction():
            await guard_write(conn)
            extra = {"files": file_refs} if exchange and direction == "out" and file_refs else {}
            if exchange and direction == "out" and thread:
                extra["thread"] = thread
            await self._insert(conn, surface, direction, text, key, exchange, at, extra)

        if direction == "out" and exchange:
            self.discussions.maintain(key, surface)

    async def _insert(self, conn, surface, direction, text, key, exchange, at, extra):
        row = await conn.fetchrow(
            "INSERT INTO chat_messages (direction, payload_enc,"
            " surface_token, key_version, scope_token, exchange_token, created_at)"
            " VALUES ($1, $2, $3, $4, $5, $6, COALESCE($7::timestamptz, now())) RETURNING id",
            direction,
            b"",  # placeholder until the id exists; replaced below, same transaction
            self._cipher.blind_token("source", surface),
            self._cipher.key_id,
            self._cipher.blind_token("chat.scope", key) if key else None,
            self._cipher.blind_token("chat.exchange", key + exchange) if exchange else None,
            at if isinstance(at, datetime) and at.utcoffset() is not None else None,
        )
        blob = self._cipher.encrypt_json(
            {
                "text": text,
                "surface": surface,
                "scope": key,
                "exchange": exchange,
                **extra,
            },
            aad=f"chat_messages:payload_enc:{row['id']}",
        )
        await conn.execute(
            "UPDATE chat_messages SET payload_enc = $1 WHERE id = $2",
            blob,
            row["id"],
        )

        if direction == "out" and key and exchange and not extra.get("thread", {}).get("failed"):
            root = (extra.get("file_focus") or extra.get("thread") or {}).get("subject") or exchange
            try:
                async with conn.transaction():
                    await self.discussions.topics.record(
                        conn, key, surface, row["id"], root, self.discussions._open
                    )
            except AccessChanged:
                raise
            except Exception:
                logging.getLogger(__name__).warning(
                    "Topic projection skipped; the delivered transcript remains available."
                )

    async def recent(self, limit: int = 50, *, scoped: bool = False) -> list[dict[str, Any]]:
        key = scope_key()
        if scoped and not key:
            return []
        rows = await self._pool.fetch(
            "SELECT id, direction, created_at, payload_enc"
            " FROM chat_messages"
            + (" WHERE scope_token = $2" if scoped else "")
            + " ORDER BY id DESC LIMIT $1",
            limit,
            *([self._cipher.blind_token("chat.scope", key)] if scoped else []),
        )
        out: list[dict[str, Any]] = []
        for row in reversed(rows):  # oldest first for display
            try:
                payload = self._cipher.decrypt_json(
                    row["payload_enc"], aad=f"chat_messages:payload_enc:{row['id']}"
                )
            except Exception:
                continue
            if (
                payload.get("surface") == "whatsapp"
                or scoped
                and not eligible(payload.get("scope"))
            ):
                continue
            out.append(
                {
                    "surface": str(payload.get("surface", "")),
                    "direction": row["direction"],
                    "text": payload.get("text", ""),
                    "at": row["created_at"].isoformat(),
                    **({"exchange": payload.get("exchange", "")} if scoped else {}),
                    **(payload.get("thread", {}) if scoped else {}),
                    **(
                        {"file_refs": tuple(payload["files"])}
                        if scoped and payload.get("files")
                        else {}
                    ),
                }
            )
        return out

    def _open_scoped(self, row, key, query_vector=None):
        data = self._cipher.decrypt_json(
            row["payload_enc"], aad=f"chat_messages:payload_enc:{row['id']}"
        )
        if data.get("scope") != key or not data.get("text", "").strip():
            return None
        similarity = 0.0
        if query_vector and data.get("model") == self._embedder.model and data.get("vector"):
            vector = unpack_vector(base64.b64decode(data["vector"]))
            if len(vector) == len(query_vector):
                score = sum(x * y for x, y in zip(vector, query_vector, strict=True))
                if score >= 0.5:
                    similarity = score
        return {
            "similarity": similarity,
            "id": row["id"],
            "direction": row["direction"],
            "text": data["text"],
            "created_at": row["created_at"],
            "exchange": data.get("exchange", ""),
        }

    async def search(
        self, query: TranscriptQuery, *, exclude: set[str], semantic: dict[str, float]
    ) -> str:
        """Stream one verified chat. Keep only the best N distinct exchanges.

        The cursor pays for the cold scan only on a targeted lookup. Indexed
        date-only and chronological searches can stop after the first page.
        """
        scope = current_scope()
        if not scope:
            return ""
        whatsapp = scope.surface == "whatsapp"
        home = whatsapp_history_key() if whatsapp else scope.key
        if not home:
            return ""
        await require_access()
        query_vector = None
        if whatsapp:
            semantic = {}
            if query.terms and not query.phrase and query.speaker != "out":
                query_vector = await self._embed(query.topic, "query")
                await require_access()
        token = self._cipher.blind_token("chat.scope", home)
        order = "ASC" if query.order == "oldest" else "DESC"
        chronological = query.order != "relevance" or not (query.terms or query.phrase)
        # Old deletions could leave a reply without its request. Never revive
        # those or bind an unrelated adjacent message by position.
        sql = f"""SELECT id, direction, payload_enc, created_at FROM chat_messages m
            WHERE scope_token=$1 AND created_at >= COALESCE($2::timestamptz, '-infinity')
            AND created_at < COALESCE($3::timestamptz, 'infinity')
            AND ($4::text='' OR direction=$4)
            AND (direction='in' OR EXISTS (SELECT 1 FROM chat_messages r
                WHERE r.scope_token=$1 AND r.exchange_token=m.exchange_token AND r.direction='in'))
            ORDER BY created_at {order}, id {order}"""
        best = {}
        partial = False
        async with self._pool.acquire() as conn, conn.transaction(readonly=True):
            async for row in conn.cursor(
                sql, token, query.start, query.end, query.speaker, prefetch=256
            ):
                try:
                    item = self._open_scoped(row, home, query_vector)
                except (CryptoError, ValueError):
                    partial = True
                    continue
                if not item or item["exchange"] in exclude:
                    continue
                score = query.score(
                    item["text"],
                    semantic.get(item["text"], item["similarity"])
                    if item["direction"] == "in"
                    else 0.0,
                )
                if not score:
                    continue
                key = item["exchange"] or item["id"]
                rank = (0 if chronological else score, item["created_at"], item["id"])
                if key not in best or (not chronological and rank > best[key][0]):
                    best[key] = (rank, item)
                if chronological and len(best) == query.limit:
                    break
                if len(best) > query.limit:
                    del best[min(best, key=lambda k: best[k][0])]
            chosen = [item for _, item in best.values()]
            # Include one matching partner, inside the requested time window.
            links = [
                self._cipher.blind_token("chat.exchange", home + item["exchange"])
                for item in chosen
                if item["exchange"]
            ]
            if links:
                partners = await conn.fetch(
                    """SELECT DISTINCT ON (exchange_token,direction)
                    id, direction, payload_enc, created_at FROM chat_messages
                    WHERE scope_token=$1 AND exchange_token=ANY($2::bytea[])
                    AND created_at >= COALESCE($3::timestamptz, '-infinity')
                    AND created_at < COALESCE($4::timestamptz, 'infinity')
                    ORDER BY exchange_token, direction, id DESC""",
                    token,
                    links,
                    query.start,
                    query.end,
                )
                for row in partners:
                    try:
                        item = self._open_scoped(row, home)
                    except (CryptoError, ValueError):
                        partial = True
                        continue
                    if (
                        item
                        and item["exchange"] in best
                        and item["direction"] != best[item["exchange"]][1]["direction"]
                    ):
                        chosen.append(item)
        await require_access()
        chosen.sort(key=lambda item: (item["created_at"], item["id"]))
        return query.render(chosen, partial=partial)
