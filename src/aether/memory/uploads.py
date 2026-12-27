"""Bounded excerpts of encrypted files shared in this owner chat."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from ..scope import current_scope, require_access, upload_scope, visible_event
from .lexical import tokenize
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


def _prior_selection(text, terms, previous):
    """Identify the last on-file question about rows, not a column correction."""
    if not previous:
        return "", set()
    header, _, body = text.partition("\n")
    row_words = set(tokenize(body or text)) - set(tokenize(header[:100] if body else ""))
    if terms & row_words:
        return "", set()
    for question in reversed(previous):
        matched = set(tokenize(question)) & row_words
        if matched:
            return question[:600], matched
    return "", set()


def _excerpt(text, terms, limit, prior):
    if len(text) <= limit and not prior:
        return text
    # A table can contain matches on many pages. Prefer coverage of distinct
    # terms, keeping a heading and overlapping neighborhoods so a boundary
    # does not cut a name away from the value on its row.
    heading = text.partition("\n")[0][:200] if prior else text[:200]
    width = 480
    windows = {}
    for start in range(0, len(text), width // 2):
        words = set(tokenize(text[start : start + width]))
        interior = set(tokenize(text[start + 60 : start + width - 60]))
        windows[start] = (words, interior)
    wanted = set(terms) - set(tokenize(heading)) if prior else set(terms)
    prior = set(prior)
    starts = []
    used = len(heading)

    # Prefer a match inside the window to one on its cut edge.
    def rank(start):
        words, interior = windows[start]
        return len(wanted & words), len(prior & words), len(interior & (wanted | prior))

    while windows and used + width + 3 <= limit:
        start = max(windows, key=rank)
        found, _ = windows.pop(start)
        if not (wanted | prior) & found:
            break
        wanted -= found
        prior -= found
        starts.append(start)
        used += width + 3
    if not starts:
        return text[:limit]
    end = len(heading)
    parts = [heading]
    for start in sorted(starts):
        if start > end:
            parts.append(" … ")
        parts.append(text[max(end, start) : start + width])
        end = start + width
    return "".join(parts)


@dataclass(frozen=True, repr=False)
class FileContext:
    prompt: str = ""
    refs: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    focus: str = ""


async def upload_context(store, message, *, prior_refs=(), missing=False):
    selected = await select_uploads(store, message, prior_refs=prior_refs, missing=missing)
    return selected.prompt


async def available_uploads(store, message):
    """One bounded access-checked snapshot for topic matching and excerpt selection."""
    if not message.scope or message.scope != current_scope() or message.reply_file_context:
        return []
    with upload_scope():
        await require_access()
        rows = await store.recent_uploads()
        await require_access()
        return [
            row
            for row in rows
            if visible_event(row)
            and row.kind in UPLOAD_KINDS
            and isinstance(row.payload, dict)
            and row.meta.get("memory_revision") == message.memory_revision
        ]


def upload_matches(rows, terms):
    """Expose only the current question's overlapping terms, never file contents."""
    matches = {}
    for row in rows:
        data = row.payload
        source = row.meta.get("source_message") or data.get("source_message")
        if source:
            text = " ".join(
                (str(data.get("filename", "")), str(data.get("file_caption", "")), _text(data))
            )
            matches.setdefault(source, set()).update(terms.intersection(tokenize(text)))
    return matches


async def select_uploads(store, message, *, prior_refs=(), previous=(), missing=False):
    rows = await available_uploads(store, message)
    return select_excerpts(rows, message, prior_refs=prior_refs, previous=previous, missing=missing)


def select_excerpts(rows, message, *, prior_refs=(), previous=(), missing=False, comparison=False):
    topic = Topic.for_turn(message.text)
    terms = topic.terms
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
        payload = row.payload
        source = row.meta.get("source_message") or payload.get("source_message")
        direct = bool(source and source in (message.message_id, message.reply_to_id))
        active = bool(
            source and (source in prior_refs or payload.get("request_message") in prior_refs)
        )
        if not direct and (
            missing or message.attachments or (not active and (message.reply_to_id or prior_refs))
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
            direct or active or named or hits >= 2 or hits and names.intersection(tokenize(text))
        ):
            continue
        score = (direct, named and not comparison, active, hits, row.occurred_at)
        focus, prior = _prior_selection(text, terms, previous if active else ())
        excerpt = _excerpt(text, terms, 3200, prior)
        ranked.append(
            (
                score,
                source,
                excerpt,
                {
                    "file": name,
                    "type": "File type: "
                    + row.kind.removeprefix("shared_").replace("doc", "document"),
                    "format": payload.get("media_type", ""),
                    "coverage": "saved excerpt" if excerpt else "contents unavailable",
                    **({"media id": payload["media_id"]} if payload.get("media_id") else {}),
                    "channel": message.surface,
                    **(
                        {"file caption": payload["file_caption"]}
                        if payload.get("file_caption")
                        else {}
                    ),
                    "shared": row.occurred_at.date().isoformat(),
                    **(
                        {"latest row selection": focus}
                        if focus
                        else {"earlier question": str(payload.get("caption") or "")[:600]}
                    ),
                    "excerpt": excerpt or "No readable text available.",
                },
            )
        )
    ranked.sort(key=lambda item: item[0], reverse=True)
    if not ranked:
        return FileContext()
    best = ranked[0][0]
    chosen = [item for item in ranked if item[0][:3] == best[:3]][:2]
    return FileContext(
        json.dumps([entry for _, _, _, entry in chosen], ensure_ascii=False),
        tuple(source for _, source, _, _ in chosen if source),
        tuple(text for _, _, text, _ in chosen if text),
        chosen[0][3].get("latest row selection", "") if len(chosen) == 1 else "",
    )
