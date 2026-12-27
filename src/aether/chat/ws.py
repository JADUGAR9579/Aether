"""Encrypted conversation history for connected apps."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import asyncpg

from ..memory.crypto import Cipher, CryptoError
from ..memory.storage import guard_write
from ..scope import current_scope, eligible, require_access, scope_key
from .search import TranscriptQuery


class ChatHistory:
    """The chat transcript, encrypted at rest like everything personal."""

    def __init__(self, pool: asyncpg.Pool, cipher: Cipher) -> None:
        self._pool = pool
        self._cipher = cipher

    async def append(
        self,
        surface: str,
        direction: str,
        text: str,
        *,
        exchange: str = "",
        file_refs: tuple[str, ...] = (),
        at: datetime | None = None,
    ) -> None:
        scope = current_scope()
        if scope and (surface != scope.surface or surface == "whatsapp"):
            return
        key = scope_key()
        exchange = exchange if key else ""
        async with self._pool.acquire() as conn, conn.transaction():
            await guard_write(conn)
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
                    **(
                        {"files": file_refs}
                        if exchange and direction == "out" and file_refs
                        else {}
                    ),
                },
                aad=f"chat_messages:payload_enc:{row['id']}",
            )
            await conn.execute(
                "UPDATE chat_messages SET payload_enc = $1 WHERE id = $2",
                blob,
                row["id"],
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
            if scoped and not eligible(payload.get("scope")):
                continue
            out.append(
                {
                    "surface": str(payload.get("surface", "")),
                    "direction": row["direction"],
                    "text": payload.get("text", ""),
                    "at": row["created_at"].isoformat(),
                    **({"exchange": payload.get("exchange", "")} if scoped else {}),
                    **(
                        {"file_refs": tuple(payload["files"])}
                        if scoped and payload.get("files")
                        else {}
                    ),
                }
            )
        return out

    def _open_scoped(self, row):
        data = self._cipher.decrypt_json(
            row["payload_enc"], aad=f"chat_messages:payload_enc:{row['id']}"
        )
        if not eligible(data.get("scope")) or not data.get("text", "").strip():
            return None
        return {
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

        The cursor pays for the cold scan only on an explicit lookup. Indexed
        date-only and chronological searches can stop after the first page.
        """
        scope = current_scope()
        if not scope or scope.surface == "whatsapp":
            return ""
        await require_access()
        token = self._cipher.blind_token("chat.scope", scope.key)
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
                    item = self._open_scoped(row)
                except (CryptoError, ValueError):
                    partial = True
                    continue
                if not item or item["exchange"] in exclude:
                    continue
                score = query.score(
                    item["text"],
                    semantic.get(item["text"], 0.0) if item["direction"] == "in" else 0.0,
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
                self._cipher.blind_token("chat.exchange", scope.key + item["exchange"])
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
                        item = self._open_scoped(row)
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
