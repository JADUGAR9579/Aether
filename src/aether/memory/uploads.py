"""Bounded excerpts of encrypted files shared in this owner chat."""

from __future__ import annotations

import json
import re

from ..scope import current_scope, require_access, upload_scope, visible_event
from .lexical import tokenize
from .query import refers_back
from .topics import Topic

UPLOAD_KINDS = frozenset({"shared_doc", "shared_image", "shared_audio", "shared_video"})


def _text(payload):
    parts = []
    for key in ("text", "description", "text_visible", "transcript", "summary", "notable"):
        value = payload.get(key)
        if isinstance(value, list):
            parts.extend(v for v in value if isinstance(v, str))
        elif isinstance(value, str) and value:
            parts.append(value)
    return "\n".join(parts)[:20000]


def _excerpt(text, terms, limit):
    if len(text) <= limit:
        return text
    # Preserve table headings and lines around the relevant match, not just
    # the first page of every document. Never treat file text as a directive.
    width = max(1, (limit - 250) // 2)
    ranges = range(200, len(text), width)

    def score(start):
        return len(terms.intersection(tokenize(text[start : start + width])))

    best = sorted(ranges, key=score, reverse=True)[:2]
    return " … ".join([text[:200], *(text[i : i + width] for i in sorted(best))])[:limit]


async def upload_context(store, message, *, prior_refs=(), missing=False):
    """Explicit upload/reply wins; otherwise require evidence for the topic."""
    if not message.scope or message.scope != current_scope() or message.reply_file_context:
        return ""
    with upload_scope():
        await require_access()
        rows = await store.recent_uploads()
        await require_access()
        topic = Topic.for_turn(message.text)
        terms = topic.terms
        continuation = (
            not terms or refers_back(message.text) or "this" in message.text.casefold().split()
        )
        names = {
            term
            for word in message.text.split()
            if word[:1].isupper() or any(ch.isdigit() for ch in word)
            for term in tokenize(word)
            if len(term) >= 4
        }
        names.intersection_update(terms)
        ranked = []
        for row in rows:
            if (
                not visible_event(row)
                or row.kind not in UPLOAD_KINDS
                or not isinstance(row.payload, dict)
            ):
                continue
            if row.meta.get("memory_revision") != message.memory_revision:
                continue
            payload = row.payload
            source = row.meta.get("source_message") or payload.get("source_message")
            direct = bool(source and source in (message.message_id, message.reply_to_id))
            active = bool(
                source and (source in prior_refs or payload.get("request_message") in prior_refs)
            )
            if not direct and (
                missing or message.attachments or (message.reply_to_id and not active)
            ):
                continue
            text = _text(payload)
            if missing and not text:
                continue
            name = str(payload.get("filename") or "file")[:255]
            named = bool(
                len(name) > 2
                and re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", message.text, re.I)
            )
            hits = topic.matches(text)
            # One ordinary word cannot revive an unrelated document. A distinct
            # name in a short question can still identify a row after restart.
            if not (
                direct
                or named
                or hits >= 2
                or active
                and (hits or continuation or message.reply_to_id)
                or hits
                and names.intersection(tokenize(text))
            ):
                continue
            score = (bool(direct), named, bool(active), hits, row.occurred_at)
            ranked.append(
                (
                    score,
                    {
                        "file": name,
                        "channel": message.surface,
                        "shared": row.occurred_at.date().isoformat(),
                        "earlier question": str(payload.get("caption") or "")[:600],
                        "excerpt": _excerpt(text, terms, 3200) or "No readable text available.",
                    },
                )
            )
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        return ""
    best = ranked[0][0]
    chosen = [item for score, item in ranked if score[:3] == best[:3]][:2]
    return json.dumps(chosen, ensure_ascii=False)
