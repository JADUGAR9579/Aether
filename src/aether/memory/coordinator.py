"""Shared, source-aware allocation for chat, review and authorized work context."""

from __future__ import annotations

from dataclasses import dataclass


def token_cost(text):
    # Conservative language-independent approximation. Do not require a
    # tokenizer for a particular provider, or charge a model call to count.
    return (len(text.encode("utf-8")) + 2) // 3


@dataclass(frozen=True)
class ContextCoordinator:
    budget: int

    def allocate(self, conversation, *, allow, read, head, request):
        if (
            not allow
            or conversation.files
            or conversation.ambiguous
            or conversation.comparison
            or (read and (read.work_revision or read.ambiguity or read.comparison or read.gaps))
        ):
            return "", ""
        room = max(0, self.budget - token_cost(head) - token_cost(request))
        # Preserve complete structured sets and correction ordering. Do not
        # silently cut the last few items off a list or renumber exclusions.
        notes = conversation.notes().splitlines()
        chosen = []
        for block in reversed(notes):
            cost = token_cost(block) + 1
            if cost <= room:
                chosen.insert(0, block)
                room -= cost
        if not chosen:
            return "", ""
        state = conversation.discussion
        source = ["earlier exchanges"]
        if state.results:
            source.append(
                "the displayed list and its exclusions" if state.excluded else "the displayed list"
            )
        if state.owner:
            source.append("your updates")
        if state.questions:
            source.append("open questions")
        return "\n".join(chosen), "Used " + ", ".join(
            source
        ) + " from this chat as context, not proof."

    def dialogue(self, history, slots, room):
        left = max(0, self.budget - sum(token_cost(m.text) for m in history))
        return min(room, max(1000, left * 3)), min(slots, max(2, 2 * (left // 220)))

    @staticmethod
    def projection(state):
        """Owner excerpts only. Never include model answers, tools, quotes or IDs."""
        return "\n".join(dict.fromkeys(state.get("summary", ())))[:1100]
