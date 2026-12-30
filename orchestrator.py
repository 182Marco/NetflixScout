from __future__ import annotations

import json
import logging
import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence, runtime_checkable

from openai import OpenAI

from answer_stream import AnswerFieldStream
from clock import clock_rule
from result_sets import BLOCKED_BY_SCOPE, REPLACE, replace_block, replace_k, replace_constraints, exclude_payload, shown_block, RESTRICTABLE_TOOLS, SEED_EXPANSION, STRICT_SUBSET, Scope, ScopeItems, check_scope_step, scoped_works, parse_scope, restrict_payload, scope_block, scope_items, seed_block, seed_items, seed_payload, sets_block

from wikipedia_identity import WIKIPEDIA_TOOL, with_known_identity
from turn import (
    OUTCOME_EMPTY,
    OUTCOME_OK,
    RESULT_FOLLOW_UP,
    RESULT_NEXT_STEPS,
    STAGE_ANSWERING,
    STEP_PLANNING,
    STEP_QUERY_REWRITE,
    STEP_TOOL_OUTCOME,
    STEP_TOOL_SELECTION,
    TOOL_PARAM_EXCLUDE,
    TOOL_PARAM_RESTRICT_TO,
    TOOL_PARAM_SEEDS,
    TOOL_PARAM_TURN_ID,
    NullObserver,
    ResultSet,
    TraceStep,
    TurnObserver,
    label_language,
    language_name,
)

DEFAULT_FINAL_INSTRUCTIONS = (
    "Sei l'orchestratore di un sistema multi-tool. "
    "Usa esclusivamente i risultati strutturati ricevuti dal tool. "
    "Non inventare informazioni. "
    "Se i risultati non contengono dati sufficienti, rispondi in modo trasparente. "
    "Scrivi una risposta finale chiara, utile e veritiera per l'utente."
)

# Planner decision with no tool: the request cannot be answered without information only the
# user has (e.g. "that Sorrentino movie" with no history). The planner's question is the answer.
CLARIFICATION = "clarification"
# Planner result: every part of the request contradicts a setting, so no tool runs (see `SettingsPolicy`).
CONFLICT_ONLY = "conflict_only"

# Ceiling of tool runs in one turn when `orchestrator.max_tool_calls_per_turn` is not set.
DEFAULT_MAX_TOOL_CALLS = 10
# Per-turn limits used when the config does not set them: planner calls, seconds of the tool
# loop, and tokens spent by the planner calls (see `_Limits`).
DEFAULT_MAX_ITERATIONS = 12
DEFAULT_MAX_EXECUTION_TIME = 180
DEFAULT_TOKEN_BUDGET = 200_000
# Characters of one tool result shown to the planner when it chooses the next step.
STEP_SUMMARY_CHARS = 2500


class _Limits:
    """The per-turn limits of one `run`: planner calls, wall-clock seconds and planner tokens.

    `exceeded()` is checked before every further planner call, so a step that would start after
    a limit is reached never starts; the turn then answers with the results it already has.
    """

    def __init__(self, config: Mapping[str, Any]) -> None:
        self.max_iterations = max(int(config.get("max_iterations", DEFAULT_MAX_ITERATIONS)), 1)
        self.max_execution_time = float(config.get("max_execution_time", DEFAULT_MAX_EXECUTION_TIME))
        self.token_budget = int(config.get("token_budget", DEFAULT_TOKEN_BUDGET))
        self.started = time.monotonic()
        self.iterations = 0
        self.tokens = 0
        # One entry per planner call, for the turn timings (measurement only, nothing reads it to decide).
        self.calls: list[dict[str, Any]] = []

    def record(self, response: Any, *, kind: str = "planner", ms: int | None = None) -> None:
        """Count one planner call and the tokens its response reports (0 when it reports none)."""
        self.iterations += 1
        usage = getattr(response, "usage", None)
        total = getattr(usage, "total_tokens", None)
        if isinstance(total, int):
            self.tokens += total
        entry: dict[str, Any] = {"kind": kind, "ms": ms}
        for field, name in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens")):
            value = getattr(usage, field, None)
            if isinstance(value, int):
                entry[name] = value
        self.calls.append(entry)

    def record_failure(self, *, kind: str, ms: int) -> None:
        """A planner call that raised: its time is still spent, but it is not counted as an iteration."""
        self.calls.append({"kind": kind, "ms": ms, "failed": True})

    def timings(self) -> dict[str, Any]:
        """Planner calls of the turn: how many, and the milliseconds each took."""
        done = [c for c in self.calls if c.get("ms") is not None]
        return {"planner_calls": len(self.calls), "planner_ms": sum(c["ms"] for c in done), "planner": list(self.calls)}

    def exceeded(self) -> str | None:
        """The stop reason of the first limit already reached, else None."""
        if self.iterations >= self.max_iterations:
            return STOP_MAX_ITERATIONS
        if time.monotonic() - self.started >= self.max_execution_time:
            return STOP_MAX_EXECUTION_TIME
        if self.tokens >= self.token_budget:
            return STOP_TOKEN_BUDGET
        return None


@dataclass
class _Plan:
    """One planner decision: the tool to run and whether another step is expected after it."""

    tool: str
    arguments: dict[str, Any]
    standalone_query: str
    more_steps: bool = False
    # Parts of the request, each with the tool that answers it: [{"part": ..., "tool": ...}].
    parts: list[dict[str, str]] = field(default_factory=list)
    # Why the planner could not decide and a default tool was used (None: it decided).
    fallback: str | None = None
    # Requests that contradict a user setting, as the planner declared them: [{"setting": ..., "requested": ...}].
    conflicts: list[dict[str, str]] = field(default_factory=list)
    # The scope declared against the lists shown earlier (None: none, or rejected: then `scope_rejected` says why). See `result_sets.py`.
    scope: Scope | None = None
    scope_rejected: str | None = None


# Codes of `decision["planning"]["fallbacks"]`: moments the turn went on with less than planned.
FALLBACK_PLANNER_FAILED = "planner_failed"
FALLBACK_LOW_CONFIDENCE = "low_confidence"
FALLBACK_UNKNOWN_TOOL = "unknown_tool"
FALLBACK_NEXT_STEP = "next_step_failed"
FALLBACK_MAX_CALLS = "max_tool_calls"
# Stop reasons of the per-turn limits that `_Limits` enforces; each is also its fallback code.
STOP_MAX_ITERATIONS = "max_iterations"
STOP_MAX_EXECUTION_TIME = "max_execution_time"
STOP_TOKEN_BUDGET = "token_budget"
LIMIT_STOPS = (FALLBACK_MAX_CALLS, STOP_MAX_ITERATIONS, STOP_MAX_EXECUTION_TIME, STOP_TOKEN_BUDGET)
FALLBACK_ANSWER = "answer_failed"
FALLBACK_BLOCKED_BY_SCOPE = BLOCKED_BY_SCOPE
FALLBACK_BLOCKED_BY_SETTING = "blocked_by_setting"
FALLBACK_PARTLY_BLOCKED_BY_SETTING = "partly_blocked_by_setting"
MAX_BLOCKED_STEPS = 2

MAX_PARTS = 6


def _parse_parts(payload: dict[str, Any], allowed: list[str]) -> list[dict[str, str]]:
    """The planner's `parts`, keeping only well-formed entries that name an allowed tool."""
    raw = payload.get("parts")
    if not isinstance(raw, list):
        return []
    parts = []
    for item in raw[:MAX_PARTS]:
        if isinstance(item, dict) and item.get("tool") in allowed and str(item.get("part") or "").strip():
            parts.append({"part": str(item["part"]).strip()[:200], "tool": item["tool"]})
    return parts


def _pending_parts(parts: list[dict[str, str]], calls: list[_Call]) -> list[dict[str, str]]:
    """Parts whose tool has not run yet in this turn."""
    ran = {call.tool for call in calls}
    return [part for part in parts if part["tool"] not in ran]


# Contract of the next-step answer (stated to the planner in `NEXT_STEP_FORMAT`): `{"done": true}` ends the
# turn. A null or empty `tool_name`, or one of these words, is the same signal ONLY because the contract says
# so, and only if the planner does not also say `done: false` or `more_steps: true`. Anything else that names
# no tool (`{}`, a lone `confidence`, `done: false`, a string for `done`...) is an incomplete answer.
STOP_TOOL_NAMES = frozenset({"done", "none", "stop"})

NEXT_STEP_FORMAT = (
    "\nFormato di QUESTA risposta (prevale su quello indicato sopra per il primo passo; non scrivere "
    "standalone_query, parts né needs_clarification): per concludere rispondi {\"done\": true}. Equivale a "
    "concludere anche {\"tool_name\": null}, oppure un tool_name uguale a \"done\", \"none\" o \"stop\", "
    "purché more_steps non sia true e done non sia false. Per continuare rispondi con tool_name, arguments, "
    "confidence e more_steps. Non rispondere mai con un oggetto privo sia di done sia di tool_name."
)

NEXT_DONE = "done"
NEXT_STEP = "step"
NEXT_INCOMPLETE = "incomplete"


def _classify_next_step(payload: dict[str, Any]) -> tuple[str, str | None]:
    """`(kind, tool_name)` of the planner's answer for the next step.

    `done`: `{"done": true}` (a real boolean), or a stop signal of the contract (`tool_name` null, empty or
    `done`/`none`/`stop`) not contradicted by `done: false` or `more_steps: true`. `step`: a tool is named.
    `incomplete`: anything else, a contradiction included. Pure.
    """
    if payload.get("done") is True:
        return NEXT_DONE, None
    if "done" in payload and payload["done"] is not False and payload["done"] is not None:
        return NEXT_INCOMPLETE, None  # "true", 1...: not the boolean the contract asks for
    keys = [key for key in ("tool_name", "tool") if key in payload]
    if not keys:
        return NEXT_INCOMPLETE, None
    values = [payload[key] for key in keys]
    named = next((v.strip() for v in values if isinstance(v, str) and v.strip().lower() not in STOP_TOOL_NAMES | {""}), None)
    if named is not None:
        return NEXT_STEP, named
    stop_signal = all(v is None or (isinstance(v, str) and v.strip().lower() in STOP_TOOL_NAMES | {""}) for v in values)
    if stop_signal and payload.get("done") is not False and payload.get("more_steps") is not True:
        return NEXT_DONE, None
    return NEXT_INCOMPLETE, None


# Keys of the planner's answers the loop knows; any other key is reported as `<key>`.
_PLANNER_KEYS = frozenset(
    {
        "standalone_query", "tool_name", "tool", "arguments", "confidence", "parts", "more_steps", "done",
        "needs_clarification", "clarification_question", "conflicts",
    }
)


def _scalar(value: Any) -> Any:
    """Booleans, numbers and null as they are; any string only by its type (never free text)."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"<{type(value).__name__}>"


def _planner_detail(payload: Any, known_tools: Iterable[str]) -> dict[str, Any]:
    """What the planner answered for the next step, for the diagnostics, without free text or arguments:
    the known key names (others as `<key>`), the scalar fields the loop reads, and the tool name only if it
    is one of the app's tools or a stop word of the contract (else `<str>`)."""
    if not isinstance(payload, dict):
        return {"type": type(payload).__name__}
    detail: dict[str, Any] = {"keys": [key if key in _PLANNER_KEYS else "<key>" for key in list(payload)[:12]]}
    for name in ("done", "confidence", "more_steps"):
        if name in payload:
            detail[name] = _scalar(payload[name])
    for name in ("tool_name", "tool"):
        if name in payload:
            value = payload[name]
            known = isinstance(value, str) and (value in set(known_tools) or value.strip().lower() in STOP_TOOL_NAMES | {""})
            detail[name] = value if known else _scalar(value)
    return detail


def _follow_up(tool_result: dict[str, Any]) -> dict[str, Any] | None:
    """The tool's offer to give more (`turn.RESULT_FOLLOW_UP`), only when it says it is available."""
    follow_up = tool_result.get(RESULT_FOLLOW_UP)
    return follow_up if isinstance(follow_up, dict) and follow_up.get("available") is True else None


def _sql_ms(tool_result: dict[str, Any]) -> float:
    """Milliseconds the local database spent on a tool result (only `cinema_sql` reports them, in its trace)."""
    total = 0.0
    for step in tool_result.get("trace") or []:
        data = step.get("data") if isinstance(step, dict) else None
        if isinstance(data, dict) and step.get("kind") == "cinema_sql_calls":
            total += sum(float(q.get("ms") or 0) for q in data.get("queries") or [] if isinstance(q, dict))
    return round(total, 2)


def _http_calls(tool_result: dict[str, Any]) -> int:
    """Requests the tool really sent (the `calls` of its trace steps)."""
    return sum(len(step["data"].get("calls") or []) for step in tool_result.get("trace") or [] if isinstance(step, dict) and isinstance(step.get("data"), dict))


@dataclass
class _Call:
    """One tool run of the turn."""

    tool: str
    arguments: dict[str, Any]
    result: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Tool(Protocol):
    name: str
    description: str
    input_schema: dict[str, Any]

    def run(
        self,
        *,
        query: str,
        params: dict[str, Any] | None = None,
        conversation_history: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        ...


@runtime_checkable
class SettingsPolicy(Protocol):
    """User settings that PREVAIL over an explicit request (see `preferences/policy.py`).

    `check_step` is the deterministic guard: the arguments that may run (None = the whole step is forbidden, `setting` says which
    setting forbids it). `conflict_sentence` is the fixed sentence that opens the answer when a request contradicts a setting.
    """

    def known_settings(self) -> Sequence[str]:
        ...

    def check_step(self, tool: str, arguments: dict[str, Any]) -> Any:
        ...

    def conflict_sentence(self, conflicts: list[dict[str, Any]], language: str | None, *, nothing_left: bool = False) -> str:
        ...

    def answer_note(self, conflicts: list[dict[str, Any]]) -> str:
        ...


def _parse_conflicts(payload: Any, known: Sequence[str]) -> list[dict[str, str]]:
    """The planner's declared conflicts, restricted to known settings and short plain text. Pure."""
    raw = payload.get("conflicts") if isinstance(payload, dict) else None
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("setting") in known and item["setting"] not in {c["setting"] for c in out}:
            out.append({"setting": item["setting"], "requested": str(item.get("requested") or "")[:120]})
    return out


logger = logging.getLogger(__name__)


@runtime_checkable
class Enricher(Protocol):
    """Completes the result of one tool before the final answer (e.g. TMDb metadata for RAG hits).

    It must keep the tool result contract (`query`, `chunks`, `metadata`, `trace`) and must
    not reorder `chunks`.
    """

    def enrich(self, *, tool_result: dict[str, Any]) -> dict[str, Any]:
        ...


def _split_structured_output(text: str) -> tuple[str, list[Any]]:
    """`(answer, lists)` of the structured final output; ValueError if it is not usable."""
    payload = json.loads(text)
    answer = payload.get("answer") if isinstance(payload, dict) else None
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("structured final output without an answer")
    lists = payload.get("lists")
    return answer.strip(), lists if isinstance(lists, list) else []


FALLBACK_NO_ANSWER = "Non ho abbastanza informazioni per rispondere."
# The same fallback by turn language (it, en, de; English for any other). `FALLBACK_NO_ANSWER`
# stays the Italian text, used when the caller gives no language.
NO_ANSWER_TEXTS = {
    "it": FALLBACK_NO_ANSWER,
    "en": "I do not have enough information to answer.",
    "de": "Ich habe nicht genug Informationen, um zu antworten.",
}


def _no_answer(language: str | None) -> str:
    return NO_ANSWER_TEXTS[label_language(language)] if language else FALLBACK_NO_ANSWER


def _answer_language_rule(language: str | None) -> str:
    """One instruction: the answer is written in the language of the user's LATEST message,
    whatever the language of the sources and of the conversation. Empty without a language."""
    if not language:
        return ""
    return (
        f"Scrivi la risposta in {language_name(language)} (la lingua dell'ultimo messaggio dell'utente), "
        "qualunque sia la lingua delle fonti, dei dati ricevuti e dei messaggi precedenti; "
        "titoli originali e nomi propri restano invariati."
    )


def _planner_language_rule(language: str | None) -> str:
    """For the planner: every text the user reads (rewritten query, parts, clarification) uses the language of the latest message."""
    if not language:
        return ""
    return (
        f"L'ultimo messaggio dell'utente è in {language_name(language)}. L'utente legge standalone_query, i testi "
        f"di parts (part) e clarification_question: scrivili in {language_name(language)}, anche se queste istruzioni, "
        "le fonti o i messaggi precedenti sono in un'altra lingua; titoli e nomi propri restano invariati."
    )

# Events of the Responses API stream that end the answer (anything else is progress or ignored).
EVENT_TEXT_DELTA = "response.output_text.delta"
EVENT_REFUSAL = ("response.refusal.delta", "response.refusal.done")
EVENT_COMPLETED = "response.completed"
EVENT_ABNORMAL_END = ("response.incomplete", "response.failed", "error")


def _consume_stream(
    events: Iterable[Any],
    raw: list[str],
    show: Callable[[str], None],
    decoder: AnswerFieldStream | None,
    usage_out: dict[str, int] | None = None,
) -> str | None:
    """Read the stream of the final answer: the raw text goes to `raw`, the text to show goes
    to `show` (decoded from the `answer` field when `decoder` is given). Returns None when the
    response completed, else why it did not (`refusal`, the event type, `no_final_event`).
    An exception of the stream propagates to the caller."""
    refused = False
    for event in events:
        kind = getattr(event, "type", None)
        if kind == EVENT_TEXT_DELTA:
            delta = getattr(event, "delta", None) or ""
            raw.append(delta)
            show(decoder.feed(delta) if decoder else delta)
        elif kind in EVENT_REFUSAL:
            refused = True
        elif kind == EVENT_COMPLETED:
            if usage_out is not None:  # measurement only
                usage = getattr(getattr(event, "response", None), "usage", None)
                for name in ("input_tokens", "output_tokens"):
                    value = getattr(usage, name, None)
                    if isinstance(value, int):
                        usage_out[name] = value
            return "refusal" if refused else None
        elif kind in EVENT_ABNORMAL_END:
            return kind
    return "no_final_event"


def _close(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


class LLMOrchestrator:
    def __init__(
        self,
        *,
        config: dict[str, Any],
        tools: Sequence[Tool],
        client: OpenAI | None = None,
        enrichers: Mapping[str, Enricher] | None = None,
    ) -> None:
        self.config = config
        self.tools = {tool.name: tool for tool in tools}
        self.client = client or OpenAI()
        # Tool name -> enricher run on that tool's result, in the same turn.
        self.enrichers = dict(enrichers or {})
        self.orchestrator_config = config.get("orchestrator", {})

    def _build_final_context(
        self,
        *,
        query: str,
        tool_result: dict[str, Any] | None = None,
        conversation_history: list[dict[str, str]] | None = None,
        tool_results: list[dict[str, Any]] | None = None,
        unexecuted: list[str] | None = None,
        scope_text: str = "",
    ) -> list[dict[str, str]]:
        """Prompt of the final answer. `tool_results` (a turn with several tools, in
        execution order) takes the place of `tool_result`; each result keeps its `tool_name`."""
        results = tool_results or [tool_result or {}]
        summary_lines = [f"Domanda utente: {query}", clock_rule()]  # the model has no clock: today's date comes from the system
        if scope_text:
            summary_lines.append(scope_text)
        if not any(results):  # an answer from the lists alone: no tool ran
            pass
        elif len(results) == 1:
            summary_lines.append(f"Tool usato: {results[0].get('tool_name') or 'unknown'}")
            summary_lines.extend(self._result_lines(results[0]))
        else:
            names = ", ".join(str(r.get("tool_name") or "unknown") for r in results)
            summary_lines.append(f"Tool usati, in ordine di esecuzione: {names}")
            for number, result in enumerate(results, start=1):
                summary_lines.append(f"--- Risultato {number}: tool {result.get('tool_name') or 'unknown'}")
                summary_lines.extend(self._result_lines(result))

        if unexecuted:
            summary_lines.append(
                "Parti della richiesta NON eseguite (nessun tool le ha cercate, quindi non c'è "
                "nessun esito da riportare): " + "; ".join(unexecuted)
            )

        history = list(conversation_history or [])
        message_payload = "\n".join(summary_lines)
        return [
            *history,
            {"role": "user", "content": message_payload},
        ]

    @staticmethod
    def _imdb_ids_line(metadata: dict[str, Any]) -> str:
        """`imdb_id` of the listed results, by position, when a tool hands them over (the film RAG in `metadata.films`, the series RAG in `metadata.series_rag.items`): the next
        planner step passes one to cinema_sql or omdb_search instead of searching the title. Empty (and the summary unchanged) when no result has one."""
        lists = [metadata.get("films")] + [v.get("items") for v in metadata.values() if isinstance(v, dict)]
        pairs = [f"{row.get('n', i)}={row['imdb_id']}" for rows in lists if isinstance(rows, list) for i, row in enumerate(rows, start=1) if isinstance(row, dict) and row.get("imdb_id")]
        return "IMDb ids of the results (position=id): " + ", ".join(pairs) if pairs else ""

    @staticmethod
    def _result_lines(tool_result: dict[str, Any]) -> list[str]:
        lines: list[str] = []
        metadata = tool_result.get("metadata") or {}
        ids = LLMOrchestrator._imdb_ids_line(metadata)
        if ids:  # first, so the summary cut (STEP_SUMMARY_CHARS) can never drop the id of a later result
            lines.append(ids)
        if metadata:
            lines.append(f"Metadata: {json.dumps(metadata, ensure_ascii=False)}")
        chunks = tool_result.get("chunks") or []
        if chunks:
            lines.append("Risultati strutturati:")
            for idx, chunk in enumerate(chunks[:10], start=1):
                text = str(chunk.get("testo") or chunk.get("content") or "").strip()
                title = chunk.get("title") or ""
                year = chunk.get("release_year") or chunk.get("release_date") or ""
                genres = chunk.get("genres") or ""
                score = chunk.get("score")
                status = f" | release_status={chunk['release_status']}" if chunk.get("release_status") else ""
                lines.append(
                    f"[{idx}] {title + ' ' + year if title or year else ''} | generi={genres} "
                    f"| score={score}{status} | {text[:600]}"
                )
        return lines

    def _final_instructions(
        self,
        tool_name: str | Sequence[str] | None,
        preferences: str = "",
        language: str | None = None,
    ) -> str:
        """`final_instructions` plus the rules of every tool that ran, if it has any
        (`tool_final_instructions`): turns of other tools do not carry them. `preferences` (the
        user's settings for this turn, composed by the caller) goes last so it governs the form; the
        language rule of the turn goes just before it."""
        base = self.orchestrator_config.get("final_instructions") or DEFAULT_FINAL_INSTRUCTIONS
        names = [tool_name] if isinstance(tool_name, str) or tool_name is None else list(tool_name)
        rules = self.orchestrator_config.get("tool_final_instructions") or {}
        extras = list(dict.fromkeys(rules[name] for name in names if name and rules.get(name)))
        rule = _answer_language_rule(language)
        return " ".join([base, *extras, *([rule] if rule else []), *([preferences] if preferences else [])])

    def _generate_final_answer(
        self,
        *,
        query: str,
        tool_result: dict[str, Any] | None = None,
        conversation_history: list[dict[str, str]] | None = None,
        tool_results: list[dict[str, Any]] | None = None,
        unexecuted: list[str] | None = None,
        failures: list[str] | None = None,
        final_output: Mapping[str, Any] | None = None,
        lists_out: list[Any] | None = None,
        on_delta: Callable[[str], None] | None = None,
        answer_preferences: str = "",
        answer_language: str | None = None,
        answer_prefix: str = "",
        usage_out: dict[str, int] | None = None,
        scope_text: str = "",
    ) -> str:
        """The answer text, written by ONE streamed call; a failure is appended to `failures`.

        `answer_prefix` (the fixed sentence that declares a conflict with a user setting) is shown first and is the start of the returned
        answer; the model continues after it.

        `on_delta` gets the text as the model writes it (with `final_output`, the decoded text of
        the `answer` field of the JSON, never JSON). Every answer reaches it, also the fallback.

        With `final_output` (web only: `{"text_format", "instructions", "answer_field"}`) the same
        call asks for a strict JSON `{"answer", "lists"}`; `answer` is returned and the raw `lists`
        are added to `lists_out`. If the stream fails (call, refusal, incomplete, invalid JSON):
        the text already shown is the answer (no lists); with none shown, the fallback text. Never
        a second call.
        """
        results = tool_results or [tool_result or {}]
        instructions = self._final_instructions(
            [r.get("tool_name") for r in results], answer_preferences, answer_language
        )
        extra: dict[str, Any] = {}
        decoder: AnswerFieldStream | None = None
        if final_output:
            instructions = f"{instructions} {final_output['instructions']}"
            extra["text"] = {"format": final_output["text_format"]}
            decoder = AnswerFieldStream(final_output.get("answer_field", "answer"))

        shown: list[str] = []

        def show(text: str) -> None:
            if text:
                shown.append(text)
                if on_delta:
                    on_delta(text)

        lead = f"{answer_prefix.strip()}\n\n" if answer_prefix.strip() else ""
        if lead:
            show(lead)
        raw: list[str] = []
        stream: Any = None
        try:
            stream = self.client.responses.create(
                model=self.orchestrator_config.get("llm_model", "gpt-5.6-luna"),
                instructions=instructions,
                input=self._build_final_context(
                    query=query,
                    tool_result=tool_result,
                    tool_results=tool_results,
                    conversation_history=conversation_history,
                    unexecuted=unexecuted,
                    scope_text=scope_text,
                ),
                stream=True,
                **extra,
            )
            ended = _consume_stream(stream, raw, show, decoder, usage_out)
        except Exception:
            ended = "error"
        finally:
            _close(stream)

        if ended is None:
            text = "".join(raw).strip()
            try:
                if final_output:
                    answer, lists = _split_structured_output(text)
                    if lists_out is not None:
                        lists_out.extend(lists)
                    return lead + answer
                if text:
                    return lead + text
                no_answer = _no_answer(answer_language)
                show(no_answer)
                return lead + no_answer
            except ValueError:
                pass  # invalid JSON or no answer: the failure path below

        if failures is not None:
            failures.append(FALLBACK_ANSWER)
        already_shown = "".join(shown).strip()
        if already_shown:
            return already_shown  # the user saw it: that is the answer
        fallback = self._fallback_answer(results, answer_language)
        show(fallback)
        return lead + fallback

    @staticmethod
    def _fallback_answer(results: list[dict[str, Any]], language: str | None = None) -> str:
        chunks = [
            chunk
            for result in results
            for chunk in (result.get("result", {}).get("chunks") or result.get("chunks") or [])
        ]
        if not chunks:
            return _no_answer(language)
        return "\n\n".join(
            chunk.get("testo", "")
            for chunk in chunks[:3]
            if isinstance(chunk, dict) and (chunk.get("testo") or chunk.get("content"))
        )

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema,
            }
            for tool in self.tools.values()
        ]

    def _tool_catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.input_schema,
                "strict": False,
            }
            for tool in self.tools.values()
        ]

    def _allowed_tool_names(self) -> list[str]:
        allowed = self.orchestrator_config.get("allowed_tools")
        if not allowed:
            return list(self.tools)
        available = [tool_name for tool_name in allowed if tool_name in self.tools]
        if available:
            return available
        return list(self.tools)

    def _required_tool_names(self) -> list[str]:
        required = self.orchestrator_config.get("required_tools") or []
        return [tool_name for tool_name in required if tool_name in self.tools]

    def _fallback_tool_name(self, allowed: list[str]) -> str:
        fallback = self.orchestrator_config.get("fallback_tool") or allowed[0]
        return fallback if fallback in self.tools else allowed[0]

    def _catalog_text(self, tool_names: list[str]) -> str:
        """Name, description and parameters of the allowed tools, for the planning prompt."""
        return "\n".join(
            json.dumps(
                {
                    "name": name,
                    "description": self.tools[name].description,
                    "parameters": self.tools[name].input_schema,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            for name in tool_names
        )

    def _tool_rules(self, allowed: list[str]) -> str:
        """Routing rules that exist only while their tool is registered and allowed (`orchestrator.tool_rules`): with the tool off the planner prompt is
        exactly what it was without it, so a disabled tool changes nothing."""
        rules = self.orchestrator_config.get("tool_rules") or {}
        return "".join(f"\n{rules[name]}" for name in allowed if name in rules and name in self.tools)

    def _planning_instructions(
        self,
        allowed: list[str],
        decision_prompt: str,
        preferences: str = "",
        language_rule: str = "",
    ) -> str:
        """Planner prompt. `preferences` (settings that steer routing) and `language_rule` are
        appended last, after the long stable prefix, and are empty when the turn carries none."""
        return (
            self.orchestrator_config.get("instructions", decision_prompt)
            + self._tool_rules(allowed)
            + "\nAllowed tools: "
            + ", ".join(allowed)
            + "\nTool catalog (arguments must follow the tool parameters):\n"
            + self._catalog_text(allowed)
            + (f"\n{language_rule}" if language_rule else "")
            + (f"\n{preferences}" if preferences else "")
        )

    def _plan_first(
        self,
        *,
        query: str,
        conversation_history: list[dict[str, str]] | None = None,
        limits: _Limits | None = None,
        planner_preferences: str = "",
        answer_language: str | None = None,
        policy: SettingsPolicy | None = None,
        result_sets: list[ResultSet] | None = None,
    ) -> _Plan:
        """First planner decision of the turn (see `_plan_turn`), plus `more_steps`."""
        allowed = self._allowed_tool_names()
        if not allowed:
            raise ValueError("No tools are available to the orchestrator.")

        history = list(conversation_history or [])
        required = self._required_tool_names()
        # First turn: nothing to resolve from history and no tool choice to make.
        if required and not history:
            return _Plan(required[0], {}, query)

        decision_prompt = (
            "Decidi quale tool usare per rispondere alla query. "
            "Ritorna un JSON con queste chiavi: standalone_query, tool_name, arguments, confidence. "
            "Se non sei sicuro, usa il fallback tool."
        )

        started = time.monotonic()
        calls_before = len(limits.calls) if limits else 0
        try:
            # One more attempt ONLY when the model wrote text that is not valid JSON (FASE 23: a stray quote after a number sent the turn to the fallback tool in 2 of 4 runs
            # of the same question); a failing call (network, API) is not retried.
            for attempt in (1, 2):
                response = self.client.responses.create(
                    model=self.orchestrator_config.get("llm_model", "gpt-5.6-luna"),
                    instructions=self._planning_instructions(
                        allowed, decision_prompt, planner_preferences, _planner_language_rule(answer_language)
                    ),
                    # Full history, unchanged and in order: a stable prompt prefix lets the
                    # provider's prompt caching reuse it across turns.
                    input=[
                        *history,
                        {"role": "user", "content": query},
                    ],
                )
                if limits:
                    limits.record(response, kind="first", ms=int((time.monotonic() - started) * 1000))
                try:
                    payload = json.loads(response.output_text.strip())
                    break
                except json.JSONDecodeError:
                    if attempt == 2:
                        raise
        except Exception:
            if limits and len(limits.calls) == calls_before:
                limits.record_failure(kind="first", ms=int((time.monotonic() - started) * 1000))
            return _Plan(
                required[0] if required else self._fallback_tool_name(allowed),
                {},
                query,
                fallback=None if required else FALLBACK_PLANNER_FAILED,
            )

        rewritten = str(payload.get("standalone_query") or "").strip()
        standalone_query = rewritten if history and rewritten else query

        if required:
            return _Plan(required[0], {}, standalone_query)

        conflicts = _parse_conflicts(payload, policy.known_settings()) if policy else []
        if conflicts and not (payload.get("tool_name") or payload.get("tool")):
            return _Plan(CONFLICT_ONLY, {}, standalone_query, conflicts=conflicts)

        question = str(payload.get("clarification_question") or "").strip()
        if payload.get("needs_clarification") is True and question:
            return _Plan(CLARIFICATION, {"question": question}, standalone_query)

        tool_name = payload.get("tool_name") or payload.get("tool") or allowed[0]
        arguments = payload.get("arguments") or {}
        confidence = payload.get("confidence")
        threshold = float(self.orchestrator_config.get("tool_confidence_threshold", 0.6))
        if tool_name in allowed and (confidence is None or confidence >= threshold):
            parts = _parse_parts(payload, allowed)
            # A part for another tool means another step, whatever `more_steps` says.
            more_steps = payload.get("more_steps") is True or any(p["tool"] != tool_name for p in parts)
            scope, rejected = parse_scope(payload, result_sets or [])
            return _Plan(tool_name, arguments, standalone_query, more_steps, parts, conflicts=conflicts, scope=scope, scope_rejected=rejected)
        return _Plan(
            self._fallback_tool_name(allowed),
            {},
            standalone_query,
            fallback=FALLBACK_UNKNOWN_TOOL if tool_name not in allowed else FALLBACK_LOW_CONFIDENCE,
            conflicts=conflicts,
        )

    def _plan_turn(
        self,
        *,
        query: str,
        conversation_history: list[dict[str, str]] | None = None,
    ) -> tuple[str, dict[str, Any], str]:
        """Pick the first tool and rewrite the query as standalone, in a single LLM call.

        Returns (tool_name, arguments, standalone_query). The standalone query is a
        property of the turn, not of the tool: it is used whatever tool runs, also when
        the tool comes from `required_tools` or from the fallback. If the LLM call fails,
        the original query is used. `CLARIFICATION` (with `{"question": ...}`) means no
        tool: the planner set `needs_clarification` and wrote the question. Never with
        `required_tools`. Later steps of the same turn come from `_plan_next`.
        """
        plan = self._plan_first(query=query, conversation_history=conversation_history)
        return plan.tool, plan.arguments, plan.standalone_query

    def _summarize_call(self, call: _Call) -> str:
        # A tool that offers more describes its result itself (`follow_up.summary`): the planner
        # needs to see what was given and what was left out, not the first characters of it.
        follow_up = call.result.get(RESULT_FOLLOW_UP)
        summary = follow_up.get("summary") if isinstance(follow_up, dict) else None
        lines = [
            f"Tool {call.tool}, arguments: {json.dumps(call.arguments, ensure_ascii=False, default=str)}",
            *([summary] if isinstance(summary, str) and summary else self._result_lines(call.result)),
        ]
        return "\n".join(lines)[:STEP_SUMMARY_CHARS]

    def _plan_next(
        self,
        *,
        query: str,
        standalone_query: str,
        conversation_history: list[dict[str, str]] | None,
        calls: list[_Call],
        parts: list[dict[str, str]] | None = None,
        limits: _Limits | None = None,
        planner_preferences: str = "",
    ) -> tuple[_Plan | None, str, dict[str, Any] | None]:
        """Next step of the turn after `calls` and why the turn stops when there is none.

        Never falls back to a tool: if the planner fails or is unsure, the turn answers with
        what it already has. Returns (plan, "", detail) or (None, stop_reason, detail); `detail` is the
        sanitized description of the planner's answer (`_planner_detail`), None if there was no answer.
        """
        allowed = self._allowed_tool_names()
        done = "\n\n".join(f"[Passo {i}] {self._summarize_call(c)}" for i, c in enumerate(calls, start=1))
        pending = _pending_parts(parts or [], calls)
        pending_text = (
            "Parti della richiesta ancora senza risultati (tool previsto): "
            + json.dumps(pending, ensure_ascii=False)
            + ". Scegli il tool di una di queste parti, con i dati già ottenuti; ritorna done solo "
            "se quei dati rendono la parte impossibile.\n\n"
            if pending
            else ""
        )
        follow_up = _follow_up(calls[-1].result)
        follow_up_text = (
            f"Il tool {calls[-1].tool} indica che può dare altro ({', '.join(map(str, follow_up.get('reasons') or []))}). "
            "Valuta se ciò che hai basta per la richiesta dell'utente: se no, scegli il passo "
            "successivo (con questo o un altro tool) usando i titoli e le sezioni elencati sopra; "
            'se sì, rispondi esattamente {"done": true}, senza altre chiavi: il formato del primo '
            "passo non vale per questa risposta.\n\n"
            if follow_up
            else ""
        )
        started = time.monotonic()
        calls_before = len(limits.calls) if limits else 0
        try:
            response = self.client.responses.create(
                model=self.orchestrator_config.get("llm_model", "gpt-5.6-luna"),
                instructions=self._planning_instructions(allowed, "", planner_preferences) + NEXT_STEP_FORMAT,
                input=[
                    *list(conversation_history or []),
                    {"role": "user", "content": query},
                    {
                        "role": "user",
                        "content": (
                            f"Passi già eseguiti in questo turno:\n{done}\n\n{pending_text}{follow_up_text}"
                            "Se i dati bastano a rispondere a tutta la richiesta, ritorna "
                            '{"done": true}. Altrimenti ritorna il passo successivo come JSON '
                            "con chiavi tool_name, arguments, confidence, more_steps (true solo "
                            "se dopo questo passo ne serve ancora un altro), usando i dati già "
                            "ottenuti (titoli, nomi) e senza ripetere un passo già eseguito."
                        ),
                    },
                ],
            )
            if limits:
                limits.record(response, kind="next", ms=int((time.monotonic() - started) * 1000))
            payload = json.loads(response.output_text.strip())
        except Exception:
            if limits and len(limits.calls) == calls_before:
                limits.record_failure(kind="next", ms=int((time.monotonic() - started) * 1000))
            return None, "planner_failed", None

        detail = _planner_detail(payload, allowed)
        if not isinstance(payload, dict):
            return None, "planner_failed", detail
        kind, tool_name = _classify_next_step(payload)
        if kind == NEXT_DONE:
            return None, "done", detail
        if kind == NEXT_INCOMPLETE:
            return None, "planner_incomplete", detail
        confidence = payload.get("confidence")
        threshold = float(self.orchestrator_config.get("tool_confidence_threshold", 0.6))
        if tool_name not in allowed or (confidence is not None and confidence < threshold):
            return None, "unknown_tool_or_low_confidence", detail
        plan = _Plan(tool_name, payload.get("arguments") or {}, standalone_query, payload.get("more_steps") is True)
        return plan, "", detail

    def _enrich(self, tool_name: str, tool_result: dict[str, Any]) -> dict[str, Any]:
        """Run the tool's enricher, if any; a failing enricher never breaks the turn."""
        enricher = self.enrichers.get(tool_name)
        if enricher is None:
            return tool_result
        try:
            return enricher.enrich(tool_result=tool_result)
        except Exception:
            logger.exception("the poster enrichment of %s failed", tool_name)
            metadata = {**(tool_result.get("metadata") or {}), "enrichment_error": True}
            return {**tool_result, "metadata": metadata}

    @staticmethod
    def _emit(observer: TurnObserver, step: TraceStep) -> None:
        """Give a step to the observer as it happens; a broken observer never breaks the turn."""
        try:
            observer.step(step)
        except Exception:
            pass

    @staticmethod
    def _emit_status(observer: TurnObserver, stage: str) -> None:
        try:
            observer.status(stage)
        except Exception:
            pass

    def _conflict_only(self, observer: TurnObserver, policy: SettingsPolicy | None, conflicts: list[dict[str, str]],
                       standalone_query: str, language: str | None) -> dict[str, Any]:
        """Nothing in the request is compatible with the settings: no tool, no model call; the answer is the fixed conflict sentence."""
        sentence = policy.conflict_sentence(conflicts, language, nothing_left=True) if policy else ""
        self._emit(observer, TraceStep(kind=STEP_TOOL_SELECTION, title="Tool scelto", data={"tool": None, "clarification": False, "settings_conflict": True}))
        self._emit_delta(observer, sentence)
        return {
            "tool": None, "tools": [], "calls": [], "clarification": False, "standalone_query": standalone_query,
            "result": {"query": standalone_query, "chunks": [], "metadata": {}, "trace": []},
            "final_answer": sentence, "settings_conflicts": conflicts,
        }

    @staticmethod
    def _planning(
        parts: list[dict[str, str]],
        calls: list[_Call],
        pending: list[dict[str, str]],
        stop_reason: str,
        fallbacks: list[str],
        planner_output: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        planning = {
            "parts": parts,
            "tools": [call.tool for call in calls],
            "pending": pending,
            "stop_reason": stop_reason,
            "fallbacks": list(fallbacks),
        }
        if planner_output is not None:
            # What the planner last answered for the next step, sanitized (no free text, no arguments).
            planning["planner_output"] = planner_output
        return planning

    @staticmethod
    def _emit_delta(observer: TurnObserver, text: str) -> None:
        try:
            observer.answer_delta(text)
        except Exception:
            pass

    @staticmethod
    def _purpose(plan: _Plan, calls: list[_Call], parts: list[dict[str, str]], standalone_query: str) -> str:
        """What this step looks for, in words: the planner's part for this tool, else the query."""
        done = sum(call.tool == plan.tool for call in calls)
        mine = [part["part"] for part in parts if part["tool"] == plan.tool]
        return mine[done] if done < len(mine) else standalone_query[:160]

    @staticmethod
    def _outcome(tool_result: dict[str, Any]) -> dict[str, Any]:
        """The tool's own `outcome`; tools that set none are judged by having chunks."""
        outcome = tool_result.get("outcome")
        if isinstance(outcome, dict) and outcome.get("status"):
            return {"status": outcome["status"], "reason": outcome.get("reason")}
        return {"status": OUTCOME_OK if tool_result.get("chunks") else OUTCOME_EMPTY, "reason": None}

    def run(
        self,
        *,
        query: str,
        conversation_history: list[dict[str, str]] | None = None,
        tool_overrides: dict[str, Any] | None = None,
        observer: TurnObserver | None = None,
        final_output: Mapping[str, Any] | None = None,
        prompt_parts: Mapping[str, str] | None = None,
        answer_language: str | None = None,
        settings_policy: SettingsPolicy | None = None,
        result_sets: list[ResultSet] | None = None,
    ) -> dict[str, Any]:
        """Run the tools the request needs, one after the other, then answer.

        The first planner call picks the first tool (and says whether more are needed); each
        later step is planned from the results so far. The loop ends when the planner is done,
        repeats a step, `max_tool_calls_per_turn` runs have happened, or a limit of
        `max_iterations` (planner calls), `max_execution_time` (seconds) or `token_budget`
        (planner tokens) is reached. The result keeps
        `tool` and `result` of the first call; `tools` and `calls` list every call in order.

        `observer` gets every step as it happens (`query_rewrite`, then per tool a
        `tool_selection` before the call and a `tool_outcome` plus the tool trace after it,
        `planning` last), so a channel can show the work while the user waits. The returned
        dict does not depend on it.

        `final_output` (web channel only, see `web_lists.final_output`) makes the final answer
        call return the answer plus structured list references in the same call; they come
        back as `final_lists`. Without it nothing changes.

        `prompt_parts` (`{"planner", "answer"}`, plain text composed by the caller from the user's
        settings, see `preferences/`) is added to the planner prompts and to the final answer
        prompt. It only shapes routing priorities and the form of the answer: it never adds a
        tool call. Without it every prompt is exactly as before.

        `answer_language` (ISO code of the user's LATEST message, from the classifier) adds one
        rule to the planner (language of a clarification question) and to the final answer prompt
        (language of the answer), and picks the language of the fixed fallback texts. Without it
        both prompts are exactly as before.

        `settings_policy` (web only, built from the user's settings) makes the settings PREVAIL over the request: a step the settings forbid
        never runs (deterministic guard, `check_step`), and when the request contradicts a setting the answer opens with the fixed conflict
        sentence, then serves the compatible part. Without it nothing changes.

        `result_sets` (the lists shown in earlier turns, see `result_sets.py`) are described to the planner after the other planner text, so that "among these"
        points at data. Without any, nothing changes.
        """
        planner_preferences = str((prompt_parts or {}).get("planner") or "")
        if result_sets:  # the lists shown earlier; without any, every planner prompt is exactly as it was
            planner_preferences = (planner_preferences + "\n" if planner_preferences else "") + sets_block(result_sets)
        answer_preferences = str((prompt_parts or {}).get("answer") or "")
        observer = observer or NullObserver()
        limits = _Limits(self.orchestrator_config)
        run_started = time.monotonic()
        tool_timings: list[dict[str, Any]] = []
        plan = self._plan_first(
            query=query,
            conversation_history=conversation_history,
            limits=limits,
            planner_preferences=planner_preferences,
            answer_language=answer_language,
            policy=settings_policy,
            result_sets=result_sets,
        )
        scope, scope_rejected = plan.scope, plan.scope_rejected
        # strict_subset: the items the request may be about (picks, then the local filter on the metadata already in the list); nothing else is searched.
        allowed: ScopeItems | None = scope_items(scope, result_sets or []) if scope and scope.mode == STRICT_SUBSET else None
        scope_source = next((rs for rs in result_sets or [] if scope and rs.set_id == scope.set_id), None)
        scope_text = scope_block(scope, allowed, scope_source) if scope and allowed is not None else ""
        # seed_expansion: the works the new search starts from (a list of the kind the tool serves; others are not seeds for it).
        seeds = seed_items(scope, result_sets or []) if scope and scope.mode == SEED_EXPANSION else ()
        seed_kind = scope_source.kind if scope_source and seeds else ""
        if seeds:
            scope_text = seed_block(scope, seeds)
        # replace: a new search for the swapped places, carrying the genres of the replaced items and the exclusions the list already had
        replacing = replace_constraints(scope, result_sets or []) if scope and scope.mode == REPLACE else {}
        replace_kind = scope_source.kind if scope_source and replacing else ""
        if scope and scope.mode == REPLACE:
            scope_text = replace_block(scope, result_sets or [], replacing)
        shown_kinds: set[str] = set()      # kinds of earlier lists a new search left out (see `TOOL_PARAM_EXCLUDE`)
        conflicts: list[dict[str, str]] = list(plan.conflicts)
        standalone_query = plan.standalone_query
        self._emit(
            observer,
            TraceStep(
                kind=STEP_QUERY_REWRITE,
                title="Query usata dai tool",
                data={"original": query, "used": standalone_query, "rewritten": standalone_query != query},
            ),
        )
        if plan.tool == CONFLICT_ONLY:
            return self._conflict_only(observer, settings_policy, conflicts, standalone_query, answer_language)
        if plan.tool == CLARIFICATION:
            # No tool and no final-answer call: nothing was looked up, so nothing is shown.
            self._emit(
                observer,
                TraceStep(kind=STEP_TOOL_SELECTION, title="Tool scelto", data={"tool": None, "clarification": True}),
            )
            self._emit_delta(observer, plan.arguments["question"])
            return {
                "tool": None,
                "tools": [],
                "calls": [],
                "clarification": True,
                "standalone_query": standalone_query,
                "result": {"query": standalone_query, "chunks": [], "metadata": {}, "trace": []},
                "final_answer": plan.arguments["question"],
            }

        limit = max(int(self.orchestrator_config.get("max_tool_calls_per_turn", DEFAULT_MAX_TOOL_CALLS)), 1)
        turn_id = uuid.uuid4().hex
        calls: list[_Call] = []
        seen: set[str] = set()
        parts = plan.parts
        fallbacks: list[str] = [plan.fallback] if plan.fallback else []
        stop_reason = "complete"
        current: _Plan | None = plan
        planner_output: dict[str, Any] | None = None
        blocked_steps = 0
        queued: list[_Plan] = []  # steps written by the code or by a tool (`confine`, `next_steps`), run before the planner is asked again
        while current is not None:
            key = f"{current.tool}:{json.dumps(current.arguments, sort_keys=True, default=str)}"
            if key in seen:
                stop_reason = "repeated_step"
                break
            seen.add(key)
            if allowed is not None:
                ok, why = check_scope_step(scope, allowed, current.tool, current.arguments)
                confine = getattr(self.tools.get(current.tool), "confine", None)
                if not ok and confine:
                    # The tool knows how to ask the same thing about the items of the list only: run that instead of giving up.
                    steps = [replace(current, arguments=args) for args in confine(current.arguments, scoped_works(allowed))]
                    if steps:
                        (current, *queued), ok = steps, True
                        seen.add(f"{current.tool}:{json.dumps(current.arguments, sort_keys=True, default=str)}")
                if not ok:
                    # Under strict_subset a discovery step (or one about a work outside the list) never runs. With a local filter the list itself already answers;
                    # without one the planner gets one or two more tries at a per-entity step, then the turn answers from the list.
                    fallbacks.append(FALLBACK_BLOCKED_BY_SCOPE)
                    blocked_steps += 1
                    note = (f"\nIl passo {current.tool} è fuori ambito ({why}): la richiesta riguarda SOLO gli elementi dell'elenco {scope.set_id}"
                            + (f" (quelli ammessi: {', '.join(it.title for it in allowed.items)})" if allowed.items else "")
                            + "; scegli un passo su uno di questi elementi per titolo o id, oppure concludi.")
                    if scope.filter or not allowed.items or blocked_steps > MAX_BLOCKED_STEPS:
                        current, stop_reason = None, BLOCKED_BY_SCOPE
                    elif calls:
                        current, stop_reason, planner_output = self._plan_next(
                            query=query, standalone_query=standalone_query, conversation_history=conversation_history, calls=calls,
                            parts=parts, limits=limits, planner_preferences=planner_preferences + note)
                    else:
                        again = self._plan_first(query=query, conversation_history=conversation_history, limits=limits,
                                                 planner_preferences=planner_preferences + note, answer_language=answer_language,
                                                 policy=settings_policy, result_sets=result_sets)
                        current, stop_reason = (None, BLOCKED_BY_SCOPE) if again.tool in (CONFLICT_ONLY, CLARIFICATION) else (again, "")
                    continue
            if settings_policy is not None:
                verdict = settings_policy.check_step(current.tool, current.arguments)
                if verdict.arguments is None:
                    # The settings forbid this step: it never runs. Ask for a compatible one (once or twice), else answer with what exists.
                    fallbacks.append(FALLBACK_BLOCKED_BY_SETTING)
                    if verdict.setting and verdict.setting not in {c["setting"] for c in conflicts}:
                        conflicts.append({"setting": verdict.setting, "requested": f"step {current.tool}"})
                    blocked_steps += 1
                    note = (f"\nIl passo {current.tool} è vietato dalle impostazioni dell'utente ({verdict.setting}): scegli un passo "
                            "compatibile con le impostazioni oppure concludi.")
                    if blocked_steps > MAX_BLOCKED_STEPS:
                        current, stop_reason = None, "blocked_by_setting"
                    elif calls:
                        current, stop_reason, planner_output = self._plan_next(
                            query=query, standalone_query=standalone_query, conversation_history=conversation_history, calls=calls,
                            parts=parts, limits=limits, planner_preferences=planner_preferences + note)
                    else:
                        again = self._plan_first(query=query, conversation_history=conversation_history, limits=limits,
                                                 planner_preferences=planner_preferences + note, answer_language=answer_language,
                                                 policy=settings_policy, result_sets=result_sets)
                        conflicts.extend(c for c in again.conflicts if c["setting"] not in {x["setting"] for x in conflicts})
                        current, stop_reason = (None, "blocked_by_setting") if again.tool in (CONFLICT_ONLY, CLARIFICATION) else (again, "")
                    if current is None and not calls:
                        return self._conflict_only(observer, settings_policy, conflicts, standalone_query, answer_language)
                    continue
                if verdict.changed:
                    fallbacks.append(FALLBACK_PARTLY_BLOCKED_BY_SETTING)
                    current = _Plan(current.tool, verdict.arguments, current.standalone_query, current.more_steps, current.parts)
            if current.tool == WIKIPEDIA_TOOL:
                known = with_known_identity(current.arguments, calls)
                if known is not current.arguments:
                    current = _Plan(current.tool, known, current.standalone_query, current.more_steps, current.parts)
            self._emit(
                observer,
                TraceStep(
                    kind=STEP_TOOL_SELECTION,
                    title="Tool scelto",
                    data={
                        "tool": current.tool,
                        "purpose": self._purpose(current, calls, parts, standalone_query),
                        "arguments": current.arguments,
                    },
                ),
            )
            started = time.monotonic()
            shown = exclude_payload(result_sets or [], RESTRICTABLE_TOOLS[current.tool]) if allowed is None and current.tool in RESTRICTABLE_TOOLS else {}
            if shown:
                shown_kinds.add(RESTRICTABLE_TOOLS[current.tool])
            tool_result = self.tools[current.tool].run(
                query=standalone_query,
                params={**(tool_overrides or {}), TOOL_PARAM_TURN_ID: turn_id, **{k: v for k, v in current.arguments.items() if k not in (TOOL_PARAM_RESTRICT_TO, TOOL_PARAM_SEEDS, TOOL_PARAM_EXCLUDE)},
                        # a replacement asks for one title per place (+1 spare): the count is the code's, not the planner's
                        **({("k_final" if current.tool == "series_rag_search" else "k_finale"): replace_k(scope)} if replacing and RESTRICTABLE_TOOLS.get(current.tool) == replace_kind else {}),
                        # only the code confines a search to a list: a value written by the planner is dropped
                        **({TOOL_PARAM_RESTRICT_TO: restrict_payload(allowed)} if allowed is not None and current.tool in RESTRICTABLE_TOOLS else {}),
                        **({TOOL_PARAM_SEEDS: seed_payload(seeds)} if seeds and RESTRICTABLE_TOOLS.get(current.tool) == seed_kind else {}),
                        # a NEW search never repeats what the user was already shown (not under strict_subset, which is about that very list)
                        **({TOOL_PARAM_EXCLUDE: {**shown, **(replacing if RESTRICTABLE_TOOLS.get(current.tool) == replace_kind else {})}} if shown else {})},
                conversation_history=conversation_history,
            )
            tool_result = self._enrich(current.tool, {**tool_result, "turn_id": turn_id})
            tool_result.pop("turn_id", None)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            tool_timings.append({"tool": current.tool, "ms": elapsed_ms, "sql_ms": _sql_ms(tool_result), "http_calls": _http_calls(tool_result)})
            calls.append(_Call(current.tool, current.arguments, tool_result))
            outcome = self._outcome(tool_result)
            self._emit(
                observer,
                TraceStep(
                    kind=STEP_TOOL_OUTCOME,
                    title="Esito",
                    data={"tool": current.tool, "elapsed_ms": elapsed_ms, **outcome},
                ),
            )
            for trace_step in tool_result.get("trace", []):
                self._emit(observer, TraceStep(**trace_step))
            if self._required_tool_names():
                stop_reason = "required_tools"
                break
            queued += [replace(current, tool=s["tool"], arguments=s["arguments"]) for s in tool_result.get(RESULT_NEXT_STEPS) or []
                       if s["tool"] in self._allowed_tool_names()]
            queued = [p for p in queued if f"{p.tool}:{json.dumps(p.arguments, sort_keys=True, default=str)}" not in seen]
            if queued:
                if len(calls) >= limit or limits.exceeded():
                    stop_reason = "max_tool_calls" if len(calls) >= limit else limits.exceeded()
                    break
                current = queued.pop(0)
                continue
            if not (current.more_steps or _pending_parts(parts, calls) or _follow_up(tool_result)):
                stop_reason = "complete"
                break
            if len(calls) >= limit:
                stop_reason = "max_tool_calls"
                break
            if exceeded := limits.exceeded():
                stop_reason = exceeded
                break
            current, stop_reason, planner_output = self._plan_next(
                query=query,
                standalone_query=standalone_query,
                conversation_history=conversation_history,
                calls=calls,
                parts=parts,
                limits=limits,
                planner_preferences=planner_preferences,
            )

        if stop_reason in LIMIT_STOPS:
            fallbacks.append(stop_reason)
        elif stop_reason in ("planner_failed", "planner_incomplete", "unknown_tool_or_low_confidence"):
            fallbacks.append(FALLBACK_NEXT_STEP)
        pending = _pending_parts(parts, calls)
        unexecuted = [f"{p['part']} (tool previsto: {p['tool']}, motivo: {stop_reason})" for p in pending]
        unexecuted += [f"{p.tool} {json.dumps(p.arguments, ensure_ascii=False)} (motivo: {stop_reason})" for p in queued]
        results = [{"tool_name": call.tool, **call.result} for call in calls]
        # Before the answer, so the lines about what was not searched come before the text. Only
        # the failure of the answer itself is known later (second, minimal step below).
        scope_info = {"scope": {"mode": scope.mode, "n": len(allowed.items) if allowed is not None else len(seeds)}} if scope and (allowed is not None or seeds) else {}
        if len(calls) > 1 or pending or fallbacks or scope_info:
            self._emit(
                observer,
                TraceStep(
                    kind=STEP_PLANNING,
                    title="Pianificazione",
                    data={**self._planning(parts, calls, pending, stop_reason, fallbacks, planner_output), **scope_info},
                ),
            )
        self._emit_status(observer, STAGE_ANSWERING)
        final_lists: list[Any] = []
        answer_failures: list[str] = []
        answer_usage: dict[str, int] = {}
        answer_started = time.monotonic()
        first_delta: list[int] = []

        def timed_delta(text: str) -> None:
            if not first_delta and text.strip():
                first_delta.append(int((time.monotonic() - answer_started) * 1000))
            self._emit_delta(observer, text)

        final_answer = self._generate_final_answer(
            query=query,
            tool_result=results[0] if len(results) == 1 else None,
            tool_results=results if len(results) > 1 else None,
            conversation_history=conversation_history,
            unexecuted=unexecuted,
            scope_text="\n".join(t for t in (scope_text, shown_block(result_sets or [], shown_kinds)) if t),
            failures=answer_failures,
            final_output=final_output,
            lists_out=final_lists,
            on_delta=timed_delta,
            usage_out=answer_usage,
            answer_preferences=(f"{answer_preferences} {settings_policy.answer_note(conflicts)}".strip() if settings_policy and conflicts else answer_preferences),
            answer_language=answer_language,
            answer_prefix=settings_policy.conflict_sentence(conflicts, answer_language) if settings_policy and conflicts else "",
        )
        if answer_failures:
            self._emit(
                observer,
                TraceStep(
                    kind=STEP_PLANNING,
                    title="Pianificazione",
                    data=self._planning([], calls, [], stop_reason, answer_failures),
                ),
            )
        fallbacks.extend(answer_failures)
        planning = self._planning(parts, calls, pending, stop_reason, fallbacks, planner_output)
        if conflicts:
            planning["settings_conflicts"] = conflicts
        # Measurement only: nothing in the loop reads these numbers.
        timings = {
            **limits.timings(),
            "tools": tool_timings,
            "tool_ms": sum(t["ms"] for t in tool_timings),
            "sql_ms": round(sum(t["sql_ms"] for t in tool_timings), 2),
            "answer_ms": int((time.monotonic() - answer_started) * 1000),
            "answer_tokens": dict(answer_usage),
            "answer_first_delta_ms": first_delta[0] if first_delta else None,
            "run_ms": int((time.monotonic() - run_started) * 1000),
        }

        return {
            "timings": timings,
            "tool": calls[0].tool if calls else None,
            "tools": [call.tool for call in calls],
            "calls": [{"tool": c.tool, "arguments": c.arguments, "result": c.result} for c in calls],
            "standalone_query": standalone_query,
            "result": calls[0].result if calls else {"query": standalone_query, "chunks": [], "metadata": {}, "trace": []},
            "planning": planning,
            "final_answer": final_answer,
            "final_lists": final_lists,
            "settings_conflicts": conflicts,
            **({"scope": scope.as_dict()} if scope else {}),
            **({"scope_rejected": scope_rejected} if scope_rejected else {}),
        }
