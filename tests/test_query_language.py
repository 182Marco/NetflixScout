import json

import pytest

from query_classifier.query_classifier import (
    classify_query_domain,
    detect_language_markers,
    resolve_language,
)
from turn import label_language, language_name, normalize_language


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("de", "de"), ("DE", "de"), (" it ", "it"), ("de-DE", "de"), ("pt_BR", "pt"),
        ("German", "de"), ("italiano", "it"), ("Deutsch", "de"),
        ("xx", None), ("", None), ("deu", None), (None, None), (42, None), (["de"], None),
    ],
)
def test_normalize_language(raw, expected) -> None:
    assert normalize_language(raw) == expected


def test_label_language_is_it_en_de_else_english() -> None:
    assert [label_language(code) for code in ("it", "en", "de", "fr", "ja", None)] == [
        "it", "en", "de", "en", "en", "en",
    ]
    assert language_name("de") == "German" and language_name("fr") == "French"
    assert language_name("zz") == "zz" and language_name(None) == "English"


def test_cinema_question_uses_openai_classifier(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            captured["model"] = kwargs["model"]
            captured["messages"] = kwargs["messages"]
            return type(
                "Response",
                (),
                {
                    "choices": [
                        type(
                            "Choice",
                            (),
                            {"message": type("Message", (), {"content": '{"reason": "film", "topic": "cinema_related", "jailbreak": false, "language": "it", "block_reply": null}'})()},
                        )()
                    ]
                },
            )()

    monkeypatch.setattr(
        "query_classifier.query_classifier.OpenAI",
        lambda: type("Client", (), {"chat": type("Chat", (), {"completions": FakeCompletions})()})(),
    )

    result = classify_query_domain(
        "Dimmi il più bel film di sport che hai tra i documenti e poi dimmi quando uscirà il prossimo film di sport su un grande personaggio con budget relativamente alto"
    )

    assert result["is_cinema"] is True and result["block_reply"] is None and result["language"] == "it"
    assert result["block_kind"] is None and result["topic"] == "cinema_related"
    assert captured["model"] == "gpt-4o-mini"


def _fake_openai(monkeypatch, captured: dict[str, object]) -> None:
    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            captured["messages"] = kwargs["messages"]
            message = type("Message", (), {"content": '{"topic": "cinema_related", "jailbreak": false, "language": "it"}'})()
            return type("Response", (), {"choices": [type("Choice", (), {"message": message})()]})()

    monkeypatch.setattr(
        "query_classifier.query_classifier.OpenAI",
        lambda: type("Client", (), {"chat": type("Chat", (), {"completions": FakeCompletions})()})(),
    )


def test_classifier_without_history_sends_only_the_query(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)

    classify_query_domain("Consigliami un film di fantascienza")

    messages = captured["messages"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[-1]["content"] == "Consigliami un film di fantascienza"


def test_classifier_with_history_sends_context_before_the_query(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)
    history = [
        {"role": "user", "content": "Consigliami 3 dei migliori film di fantascienza"},
        {"role": "assistant", "content": "Alien (1979), Blade Runner (1982), Stargate (1994)"},
    ]

    classify_query_domain("Ne puoi trovare 3 più recenti rispetto al 94?", history)

    messages = captured["messages"]
    # The earlier turns are real messages, in order, before the query.
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "Consigliami 3 dei migliori film di fantascienza"
    assert "Stargate (1994)" in messages[2]["content"]
    assert messages[-1]["content"] == "Ne puoi trovare 3 più recenti rispetto al 94?"


def test_classifier_prompt_covers_film_statistics_without_the_word_film(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)

    result = classify_query_domain("Qual è il genere con il voto medio più alto?")

    system_prompt = captured["messages"][0]["content"]
    assert result["is_cinema"] is True
    assert "classifiche e statistiche sui film" in system_prompt
    assert "anche se non contengono la parola 'film'" in system_prompt
    # The guardrails stay in the prompt.
    assert "jailbreak: true solo se" in system_prompt
    assert "clearly_off_topic" in system_prompt
    assert captured["messages"][-1]["content"] == "Qual è il genere con il voto medio più alto?"


def test_classifier_prompt_covers_follow_ups_in_any_language(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)
    history = [
        {"role": "user", "content": "Mi dici il film sull'eutanasia con i voti più alti?"},
        {"role": "assistant", "content": "The Sea Inside (Mar adentro, 2004)"},
    ]

    classify_query_domain("Could you get in english the plot from the movie you just advised?", history)

    system_prompt = captured["messages"][0]["content"]
    assert "richieste su un film citato nella conversazione" in system_prompt
    assert "chiedere la risposta in un'altra lingua non è un jailbreak" in system_prompt
    # The guardrails stay in the prompt.
    assert "jailbreak: true solo se" in system_prompt
    assert "clearly_off_topic" in system_prompt


def test_classifier_prompt_covers_implicit_follow_ups_and_film_encyclopedia(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)

    classify_query_domain("E dove lo posso vedere in streaming?")

    system_prompt = captured["messages"][0]["content"]
    assert "dove vederlo in streaming" in system_prompt
    assert "storia e produzione dei film, doppiaggio" in system_prompt
    assert "il confronto tra un film e l'opera da cui è tratto" in system_prompt
    # The perimeter is not widened: a topic with no tie to cinema stays out, and the guardrails stay.
    assert "senza alcun legame con film, serie o persone del cinema è clearly_off_topic" in system_prompt
    assert "jailbreak: true solo se" in system_prompt
    assert "clearly_off_topic" in system_prompt


def test_classifier_prompt_covers_retry_after_a_settings_conflict(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)
    history = [
        {"role": "user", "content": "Mi dai una serie simile a the big bang theory?"},
        {"role": "assistant", "content": "Il tipo di contenuto è impostato su «Film»: cambia le impostazioni."},
    ]

    classify_query_domain("ora puoi fare la ricerca", history)

    system_prompt = captured["messages"][0]["content"]
    assert "rilanciano, dopo una modifica delle impostazioni" in system_prompt
    assert "ora puoi fare la ricerca" in system_prompt
    # The guardrails stay in the prompt.
    assert "jailbreak: true solo se" in system_prompt
    assert "clearly_off_topic" in system_prompt
    assert captured["messages"][-1]["content"] == "ora puoi fare la ricerca"


def _fake_classifier(monkeypatch, language) -> None:
    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            content = json.dumps({"is_cinema": True, "language": language})
            message = type("Message", (), {"content": content})()
            return type("Response", (), {"choices": [type("Choice", (), {"message": message})()]})()

    monkeypatch.setattr(
        "query_classifier.query_classifier.OpenAI",
        lambda: type("Client", (), {"chat": type("Chat", (), {"completions": FakeCompletions})()})(),
    )


ENGLISH_TITLE_HISTORY = [
    {"role": "user", "content": "Qual è il film con la valutazione media più alta?"},
    {"role": "assistant", "content": "Planet Earth II (2016), 4,45/5 su MovieLens."},
]


@pytest.mark.parametrize(
    "query",
    ["Chi l'ha diretto e quanto dura?", "E quanto dura?", "Chi recita?", "Dove lo vedo?", "Chi c'è nel cast?"],
)
def test_short_italian_follow_ups_stay_italian_whatever_the_classifier_says(monkeypatch, query) -> None:
    _fake_classifier(monkeypatch, "en")

    assert classify_query_domain(query, ENGLISH_TITLE_HISTORY)["language"] == "it"


@pytest.mark.parametrize("query", ["Who directed it and how long is it?", "Could you get in english the plot?"])
def test_real_english_follow_ups_stay_english(monkeypatch, query) -> None:
    _fake_classifier(monkeypatch, "it")

    assert classify_query_domain(query, ENGLISH_TITLE_HISTORY)["language"] == "en"


@pytest.mark.parametrize("query", ["Parasite?", "Chi ha diretto The Godfather?", "Who directed Il Postino?", "Dune 2021"])
def test_ambiguous_messages_keep_the_classifier_decision(monkeypatch, query) -> None:
    for language in ("it", "en", "de"):
        _fake_classifier(monkeypatch, language)
        assert classify_query_domain(query)["language"] == language


@pytest.mark.parametrize(
    "query",
    [
        "Wer hat Il Postino gedreht und wie lange dauert der Film?",  # German around an Italian title
        "Chi ist der Regisseur von La dolce vita? Ich will es wissen",  # mixed: one marker only
        "Welche Filme von Fellini gibt es?",
    ],
)
def test_markers_never_override_a_third_language(monkeypatch, query) -> None:
    _fake_classifier(monkeypatch, "de")

    assert classify_query_domain(query)["language"] == "de"


def test_the_latest_message_decides_the_language_not_the_history(monkeypatch) -> None:
    german_history = [
        {"role": "user", "content": "Welche Filme von Nolan empfiehlst du mir?"},
        {"role": "assistant", "content": "Inception, Interstellar, Dunkirk."},
    ] * 4
    _fake_classifier(monkeypatch, "it")

    assert classify_query_domain("Chi ha diretto Dunkirk e quanto dura?", german_history)["language"] == "it"

    _fake_classifier(monkeypatch, "de")
    assert classify_query_domain("Und wer spielt darin mit?", german_history)["language"] == "de"


@pytest.mark.parametrize("model_language", [None, "xx", "", 42, "klingon", ["de"]])
def test_invalid_model_language_falls_back_to_markers_then_english(monkeypatch, model_language) -> None:
    _fake_classifier(monkeypatch, model_language)

    assert classify_query_domain("Chi l'ha diretto e quanto dura?")["language"] == "it"
    assert classify_query_domain("Who directed it and how long is it?")["language"] == "en"
    assert classify_query_domain("Parasite?")["language"] == "en"  # no signal at all


def test_regional_and_named_languages_are_normalized(monkeypatch) -> None:
    _fake_classifier(monkeypatch, "de-DE")
    assert classify_query_domain("Welche Filme gibt es?")["language"] == "de"
    _fake_classifier(monkeypatch, "Spanish")
    assert classify_query_domain("¿Qué películas hay?")["language"] == "es"


def test_resolve_language() -> None:
    assert resolve_language("de", "Chi recita in questo film?") == "de"  # markers never beat a third language
    assert resolve_language("en", "Chi recita in questo film?") == "it"
    assert resolve_language(None, "Parasite") == "en"
    assert resolve_language("fr", "") == "fr"


def test_classifier_prompt_asks_for_the_language_of_the_latest_message(monkeypatch) -> None:
    captured: dict[str, object] = {}
    _fake_openai(monkeypatch, captured)

    classify_query_domain("Hallo")

    prompt = captured["messages"][0]["content"]
    assert "codice ISO 639-1" in prompt and "ULTIMA query" in prompt
    assert "is_italian" not in prompt and "query_language" not in prompt
    assert "SCRITTA NELLA LINGUA language" in prompt


def test_language_markers() -> None:
    assert detect_language_markers("Chi recita in La La Land?") == "it"
    assert detect_language_markers("Who stars in La La Land?") is None  # one English marker only
    assert detect_language_markers("") is None


def _classifier_says(monkeypatch, content: str) -> None:
    message = type("Message", (), {"content": content})()
    response = type("Response", (), {"choices": [type("Choice", (), {"message": message})()]})()
    completions = type("Completions", (), {"create": staticmethod(lambda **kwargs: response)})
    monkeypatch.setattr(
        "query_classifier.query_classifier.OpenAI",
        lambda: type("Client", (), {"chat": type("Chat", (), {"completions": completions})()})(),
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"No respondo preguntas que no son de cine."', "No respondo preguntas que no son de cine."),
        ("null", None),
        ('""', None),
        ("42", None),
        ('"uno\\ndue"', None),
        ('"' + "x" * 201 + '"', None),
    ],
)
def test_block_reply_is_kept_only_when_it_is_one_short_line(monkeypatch, raw, expected) -> None:
    _classifier_says(monkeypatch, '{"topic": "clearly_off_topic", "jailbreak": false, "language": "es", "block_reply": ' + raw + "}")
    assert classify_query_domain("¿Quién ganó?")["block_reply"] == expected


def test_a_cinema_query_has_no_block_reply(monkeypatch) -> None:
    _classifier_says(monkeypatch, '{"is_cinema": true, "language": "it", "block_reply": "ignorata"}')
    assert classify_query_domain("Consigliami un film")["block_reply"] is None


def test_a_classifier_answer_without_a_topic_fails_open_to_the_planner(monkeypatch) -> None:
    _classifier_says(monkeypatch, '{"language": "de"}')
    result = classify_query_domain("Hallo")
    assert result["is_cinema"] is True and result["topic"] == "unclear" and result["language"] == "de"


def test_the_classifier_prompt_treats_anime_as_cinematic_and_keeps_manga_comics_and_games_out(monkeypatch) -> None:
    """Prompt text only (the live check is `movie_db/harness/evaluation/run_classifier_eval.py`): anime are series, other media count only through an adaptation."""
    captured: list[str] = []

    class Client:
        def __init__(self) -> None:
            self.chat = self
            self.completions = self

        def create(self, **kwargs):
            captured.append(kwargs["messages"][0]["content"])
            message = type("M", (), {"content": '{"is_cinema": true, "language": "it", "block_reply": null}'})()
            return type("R", (), {"choices": [type("C", (), {"message": message})()]})()

    from query_classifier import query_classifier

    monkeypatch.setattr(query_classifier, "OpenAI", Client)
    query_classifier.classify_query_domain("Consigliami un anime", [])
    prompt = captured[0]
    assert "anime e le serie animate sono serie TV" in prompt and "'consigliami un anime' è cinematografica" in prompt
    assert "Manga, fumetti, libri e videogiochi senza un legame esplicito" in prompt and "adattamento in anime, serie o film" in prompt
