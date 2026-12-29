"""Conversation links come only from delivered, visible exchanges."""

from dataclasses import replace

import pytest
from fakes import FakeProvider, FakeTranscript
from test_agent_loop import LoopKit, _msg

from aether.llm.types import Turn
from aether.memory.conversation import Conversation, ExchangeRef, delivered, resolve
from aether.scope import AccessChanged, use_scope


def test_failed_unanswered_and_current_messages_cannot_change_focus():
    rows = [
        {"direction": "in", "exchange": "a", "text": "Sam handles hardware"},
        {"direction": "in", "exchange": "b", "text": "Later unanswered question"},
        {"direction": "out", "exchange": "a", "text": "Done", "reply": "ra", "subject": "robot"},
        {"direction": "in", "exchange": "c", "text": "Failed question"},
        {"direction": "out", "exchange": "c", "text": "Error", "failed": True},
        {"direction": "out", "exchange": "old", "text": "Orphan"},
        {"direction": "in", "exchange": "now", "text": "Current"},
        {"direction": "out", "exchange": "now", "text": "Not delivered"},
    ]
    assert delivered(rows, [], "now") == [
        ExchangeRef("a", "Sam handles hardware", "robot", reply="ra", answer="Done")
    ]


@pytest.mark.parametrize("choice", ["99", "false", "[1,1]", "[2, 3]", '"2"', "-1"])
async def test_unclear_or_invalid_choice_never_selects_an_arbitrary_object(choice):
    prior = [
        ExchangeRef("a", "first invoice", files=("one",)),
        ExchangeRef("b", "second invoice", files=("two",)),
    ]
    model = FakeProvider([Turn(text='{"choice":' + choice + ',"local":true}')])
    selected, _ = await resolve(_msg("send the invoice"), prior, model)
    assert selected.ambiguous and selected.local and not selected.files
    assert len(model.calls) == 1 and model.calls[0][-1] == []


async def test_comparison_is_not_a_new_delivery_target_and_explicit_reply_wins():
    prior = [
        ExchangeRef("a", "first invoice", files=("one",), reply="out"),
        ExchangeRef("b", "second invoice", files=("two",)),
    ]
    model = FakeProvider([Turn(text='{"choice":[1,2],"local":true}')])
    selected, _ = await resolve(_msg("compare both invoices"), prior, model)
    assert selected.comparison and selected.files == ("one", "two") and not selected.subject
    prior.append(ExchangeRef("c", "updated invoice", subject="a", files=("new",)))
    selected, _ = await resolve(_msg("explain", reply_to_id="out"), prior, model)
    assert selected.files == ("one",) and selected.subject == "a"
    selected, _ = await resolve(_msg("explain", reply_to_id="missing"), prior, model)
    assert not selected.files and selected.local
    assert len(model.calls) == 1


async def test_resolution_access_is_rechecked_after_model_completion():
    checks = iter([True, False])

    async def valid():
        return next(checks)

    model = FakeProvider([Turn(text='{"choice":1,"local":true}')])
    with use_scope(None, valid), pytest.raises(AccessChanged):
        await resolve(
            _msg("usme kya bola?"), [ExchangeRef("a", "Robot demonstration", files=("f",))], model
        )


def test_compaction_retains_owner_correction_and_drops_other_subjects():
    turns = tuple(
        ExchangeRef(str(i), q, "a")
        for i, q in enumerate(
            [
                "Robot project",
                "Actually Sam handles hardware",
                "What else?",
                "Go on",
                "Go on",
                "Go on",
                "Go on",
            ]
        )
    )
    compacted = Conversation(turns).compact()
    assert "Robot project" in compacted and "Actually Sam handles hardware" in compacted
    assert "Go on" not in compacted


@pytest.mark.parametrize("surface", ["discord", "telegram"])
async def test_anchored_followup_preserves_correction_and_rejects_unrelated_application(surface):
    from test_topics import event, pipeline

    transcript = FakeTranscript(
        [
            {"surface": surface, "direction": "in", "exchange": "old", "text": "Orion internship"},
            {"surface": surface, "direction": "out", "exchange": "old", "text": "Which location?"},
            {
                "surface": surface,
                "direction": "in",
                "exchange": "correction",
                "text": "Actually Pune, not Mumbai",
            },
            {
                "surface": surface,
                "direction": "out",
                "exchange": "correction",
                "subject": "old",
                "text": "Understood.",
            },
        ]
    )
    provider = FakeProvider([Turn(text="Pune university students.")])
    kit = LoopKit(
        provider,
        transcript=transcript,
        query_pipeline=pipeline(
            [
                event(1, "gmail", "Orion Pune eligible students"),
                event(2, "gmail", "Distant university eligible students"),
            ]
        ),
    )
    kit.connector.name = surface
    getattr(kit.loop._config.messaging, surface).owner_id = 1
    await kit.loop._turn([replace(_msg("Am I eligible?"), surface=surface, message_id="new")], [])
    prompt = "\n".join(m.text for m in provider.calls[0][1])
    assert "Actually Pune" in prompt and "Orion Pune eligible" in prompt
    assert "Distant university" not in prompt and prompt.endswith("Am I eligible?")
    assert transcript.rows[-1]["subject"] == "old"


async def test_model_can_restore_and_correct_an_earlier_subject_without_rewriting_the_request():
    prior = [
        ExchangeRef("a", "Sam is programming the exhibition robot"),
        ExchangeRef("b", "Summer placements"),
    ]
    question = "Actually he handles hardware, not programming."
    model = FakeProvider([Turn(text='{"choice":1,"local":true}')])
    selected, _ = await resolve(_msg(question), prior, model)
    assert selected.subject == "a" and selected.local
    assert question in model.calls[0][1][0].text
    prior.append(ExchangeRef("c", question, selected.subject))
    selected, _ = await resolve(_msg("What about him?"), prior)
    assert [t.key for t in selected.turns] == ["a", "c"]
    assert question in selected.topic("What about him?").query


def test_recording_excerpt_keeps_dialogue_not_just_the_first_page():
    from aether.memory.uploads import media_excerpt, upload_text

    text = upload_text(
        {
            "description": "Short talk",
            "text_visible": ["A sign"],
            "text_spoken": ["00:01 Start", "word " * 5000, "00:55 Final answer"],
            "transcript": [{"timestamp": "00:02", "speaker": "Tom", "text": "Welcome"}],
        }
    )
    excerpt = media_excerpt(text, set(), 3200)
    assert len(excerpt) <= 3200
    assert "Short talk" in excerpt and "00:02 Tom Welcome" in excerpt
    assert "00:55 Final answer" in excerpt and "Visible text (not speech)" in excerpt


async def test_topic_resolver_knows_type_but_does_not_receive_private_transcript():
    from types import SimpleNamespace

    upload = SimpleNamespace(
        kind="shared_video", meta={"source_message": "clip"}, payload={"text": "private transcript"}
    )
    prior = [ExchangeRef("q", "check this", files=("clip",))]
    model = FakeProvider([Turn(text='{"choice":1,"local":true}')])
    selected, _ = await resolve(_msg("usme kya bola?"), prior, model, uploads=[upload])
    assert selected.files == ("clip",)
    prompt = model.calls[0][1][0].text
    assert "video" in prompt and "private transcript" not in prompt


@pytest.mark.parametrize(
    "question,expected",
    [
        ("what's place it is?", "clip"),
        ("Where was this filmed?", "clip"),
        ("What location is shown in this video?", "clip"),
        ("what's his last words", "clip"),
        ("What’s his last words?", "clip"),
        ("Which place is in the photo?", "map"),
        ("What place is in the earlier Pune image?", "map"),
    ],
)
async def test_file_detail_belongs_to_current_recording_not_a_similar_older_question(
    question, expected
):
    from types import SimpleNamespace

    prior = [
        ExchangeRef("a", "What is this place?", files=("map",)),
        ExchangeRef("b", "His last words in the newsletter?"),
        ExchangeRef("c", "I mean it", files=("clip",)),
    ]
    uploads = [
        SimpleNamespace(
            kind="shared_image",
            meta={"source_message": "map"},
            payload={"description": "A map of a place near Pune"},
        ),
        SimpleNamespace(
            kind="shared_video",
            meta={"source_message": "clip"},
            payload={"description": "A decorated motorcycle"},
        ),
    ]
    # Without the semantic provider the conservative fallback still works.
    selected, _ = await resolve(_msg(question), prior, uploads=uploads)
    assert selected.local and selected.files == (expected,)


async def test_file_detail_does_not_capture_a_named_question_or_another_source():
    from types import SimpleNamespace

    prior = [ExchangeRef("a", "I mean it", files=("clip",))]
    upload = SimpleNamespace(kind="shared_video", meta={"source_message": "clip"}, payload={})
    for question in ["What city is Jordan visiting?", "What were his last words in the email?"]:
        model = FakeProvider([Turn(text='{"choice":0,"local":false}')])
        selected, _ = await resolve(_msg(question), prior, model, uploads=[upload])
        assert model.calls and not selected.files and not selected.local


@pytest.mark.parametrize(
    "question",
    [
        "Where was this shot?",
        "याचा शेवट कसा झाला?",
        "what's wrong in it?",
        "Why would that not work?",
    ],
)
async def test_semantic_choice_precedes_recency_and_word_overlap(question):
    import json

    prior = [
        ExchangeRef("a", question, answer="An earlier list"),
        ExchangeRef("b", "See", files=("video",), answer="private file extract"),
    ]
    model = FakeProvider([Turn(text='{"choice":2,"local":true,"inspect":"detail"}')])
    selected, _ = await resolve(_msg(question), prior, model)
    assert selected.files == ("video",) and selected.inspection == "detail"
    prompt = json.loads(model.calls[0][1][0].text)
    assert prompt["topics_oldest_first"][0]["delivered_reply"] == "An earlier list"
    assert prompt["current"] == question and not model.calls[0][-1]
    assert "private file extract" not in model.calls[0][1][0].text


async def test_model_can_decline_a_lexical_match_or_return_to_an_older_file():
    prior = [ExchangeRef("a", "A", files=("one",)), ExchangeRef("b", "B", files=("two",))]
    model = FakeProvider(
        [
            Turn(text='{"choice":0,"local":false}'),
            Turn(text='{"choice":1,"local":true,"inspect":"speech"}'),
        ]
    )
    selected, _ = await resolve(_msg("it?"), prior, model)
    assert not selected.files and selected.semantic
    selected, _ = await resolve(_msg("What were the closing remarks?"), prior, model)
    assert selected.files == ("one",) and selected.inspection == "speech"
