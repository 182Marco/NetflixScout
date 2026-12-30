"""`cinema_sql`: questions about films, series, people, credits, awards, relations, companies and series structure, answered from the LOCAL
read-only cinema database. No network, no LLM, no credentials.

Not wired into the orchestrator yet (`app.py`, the planner rules, the presenters and the user settings are untouched): this module only
satisfies the `Tool` protocol so that wiring it in later is registration, not work.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from turn import (
    RESULT_NEXT_STEPS,
    OUTCOME_EMPTY,
    OUTCOME_ERROR,
    OUTCOME_OK,
    RESULT_FOLLOW_UP,
    TOOL_PARAM_TURN_ID,
    TOOL_PARAM_TURN_LANGUAGE,
    tool_outcome,
)

from .approved_views import POLICY
from .config import CinemaDbConfig
from .connection import open_database
from .constants import DEFAULT_LIMIT, MAX_LIMIT, NOTES
from .errors import CinemaSqlError, DatabaseMissing, SqlRejected
from .experimental import blocked_language_relations
from .validator import validate
from .models import CinemaSqlInput, describe_validation_errors
from .operations import ERROR, OPERATIONS, OpResult
from .policy import Policy
from .reliability import assess, follow_up_summary, offer
from .scoped import awards_fallback, confine
from .session import Session, TurnBudgets
from .trace import build_trace
from .versions import has_movielens, has_original_language, policy_for_version, schema_of_policy, schema_version_of

CINEMA_SQL_TOOL_NAME = "cinema_sql"
OK_STATUS = "ok"
ROOT = Path(__file__).resolve().parents[2]

# The user setting this tool serves ("Preferred sources"), registered in `preferences/behavior.py` (SOURCE_TOOLS, SOURCE_TOOL_OPERATIONS). Structured encyclopedic
# facts (credits, relations, companies, awards, series structure) from Wikipedia and Wikidata: `official information`. The schema-3 `ratings` operation carries
# AUDIENCE ratings (IMDb datasets, MovieLens aggregates): `user ratings`. It carries no critic score or review (Metascore, Rotten Tomatoes: omdb_search), no
# interview and no plot (so no spoilers), and covers films and series.
SOURCE_CATEGORY = "official information"
RATINGS_SOURCE_CATEGORY = "user ratings"

# Where a local gap can be looked at once, online (the planner decides; the tool only suggests).
FALLBACKS = {
    "find_work": "tmdb_search", "work_card": "tmdb_search", "cast": "tmdb_search", "crew": "tmdb_search", "find_person": "tmdb_search",
    "filmography": "tmdb_search", "collaborations": "tmdb_search", "awards": "wikipedia_search", "series": "tvmaze_search",
    "companies": "tmdb_search", "franchise": "wikidata_search", "relations": "wikidata_search", "sql": "tmdb_search",
    "ratings": "omdb_search", "movielens": "tmdb_search", "provenance": "wikipedia_search",
    "compare": "wikipedia_search", "awards_ranking": "wikipedia_search",  # awards: never TMDb, it has none
}

FINAL_INSTRUCTIONS = (
    "Se il tool usato è cinema_sql, riporta titoli, anni, ruoli, premi e relazioni esattamente come stanno nei metadata, senza nominare la "
    "provenienza dei dati e senza codici tecnici (id interni, IMDb, TMDb, Wikidata) a meno che l'utente li chieda. I dati sono quelli di un "
    "catalogo locale incompleto, soprattutto per le opere dopo il 2019: ciò che non compare non prova che non esista, quindi di' «tra quelli "
    "registrati» o simili e non presentare un elenco come completo. Se total è maggiore di shown (o truncated è vero) di' che mostri solo una "
    "parte e quanti ce ne sono in tutto. Leggi le note in notes e rispettale (per esempio il cast non ha un ordine di rilievo; «basato su» "
    "comprende remake, adattamenti e opere solo ispirate; «segue» è l'ordine in una serie, non dice se è un sequel o un prequel; gli importi "
    "restano nella valuta indicata, mai convertiti). Se status è ambiguous elenca le alternative (titolo o nome, anno, durata, regista o ruoli) e "
    "chiedi quale intende (se la richiesta ha altre parti già risolte, rispondi comunque a quelle e riporta di ogni alternativa i dati che hanno, es. la durata, senza rifiutare il confronto), dicendo quante non hai elencato se omitted_candidates è maggiore di zero; se è unverified, sono solo nomi simili, non la "
    "risposta: dillo senza scegliere; le alternative sono quelle del catalogo locale incompleto, quindi di' «tra quelle registrate» e non dire che sono le uniche; se è not_found o empty dillo senza inventare e senza dedurre che l'opera, la persona o il dato non esistano. "
    "I conteggi di episodi per stagione non sono affidabili: riporta le cifre come registrate (episodes e numbered_episodes), dicendo che il numero "
    "reale può differire, e non dichiararle certe. work_id e person_id sono identificativi interni: non citarli mai; se l'utente chiede un ID, dai imdb_id o tmdb_id. "
    "Se ha chiesto più ruoli (regia e sceneggiatura) e nei dati ne compare uno solo, dì che gli altri non sono stati letti, non che mancano. "
    "reliability dice quanto ci si può fidare di ogni campo: verified = registrato senza segnali di incompletezza; partial = vero come registrato ma l'elenco completo può "
    "essere più lungo («tra quelli registrati»); uncertain = il significato non è stabilito dai dati (non dichiararlo certo e di' perché); absent = il catalogo non lo contiene "
    "(mai «non esiste»). Se billing_order è absent il cast non ha un ordine: non presentare i primi nomi dell'elenco come protagonisti, di' che l'ordine di rilievo non è registrato "
    "oppure usa i protagonisti ottenuti da un altro passo. "
    "identity_level (se presente) dice quanto è certa l'identificazione di un'opera: verified = certa; rule_based = identificata dalla regola del titolo unico, «identificata con buona probabilità», non "
    "dichiararla certa; uncertain = la pagina italiana cita un regista non registrato per quel titolo: non presentarla come un fatto verificato, dì che l'identificazione è incerta e, se serve certezza, "
    "proponi di controllare. Per un'opera rule_based o uncertain non affermare con sicurezza regia, cast o altri dati che dipendono da quell'identificazione. "
    "Le valutazioni (ratings) sono voti del pubblico (il voto IMDb e un secondo voto di utenti), ciascuno sulla propria scala (10 e 5) con il numero di voti e la data: riporta soltanto valore, scala, numero di voti e data, non fare medie né conversioni, non chiamarle giudizio della critica e non aggiungere giudizi qualitativi "
    "(«ottimo», «molto positivo», «alto», «basso», «apprezzato») che i dati non contengono. billing_order (se presente) è l'ordine di accredito dei primi del cast: presentali come cast principale in quell'ordine; gli altri non hanno ordine. "
    "In provenance, i candidati (candidates_not_attached) sono sospetti non attribuiti, mai fatti; claims e identifiers dicono da dove viene un dato: spiegali in parole semplici e non citare id interni. "
    "Se alcuni passi sono falliti (errore, timeout, query rifiutata) ma un altro ha restituito righe, riporta quelle righe («tra quelle registrate») dicendo quali vincoli della richiesta il passo riuscito ha applicato e quali no, invece di rifiutare tutta la risposta; "
    "se un dato richiesto non ha una colonna nelle viste (es. il numero di episodi) dì che il catalogo non lo registra in modo affidabile. "
    "Non aggiungere opere, persone o premi che non compaiono nei dati."
)


def views_summary(policy: Policy = POLICY) -> str:
    """The approved views and their columns, from the policy (the one source of truth), for `operation: sql`."""
    return "; ".join(f"{v.name}({', '.join(c for c, _ in v.columns)})" for v in policy.views if v.name not in {"v_source", "v_role_type", "v_genre_label", "v_work_genre_label"})


def description_for(policy: Policy) -> str:
    """The tool description of the planner for the database the policy describes (schema 3 adds ratings, identification levels and provenance)."""
    v3 = schema_of_policy(policy) >= 3
    return (
        "Answer from the LOCAL cinema database (films, series, seasons, episodes, people, credits, awards, relations, companies, franchises"
        + ("; audience ratings with votes, identification level and provenance of the data" if v3 else "")
        + "; no " + ("critics' scores, " if v3 else "scores, ") + "plots, streaming or recent releases). Pick an `operation` and identify things by name or, better, by the ids an earlier step "
        "returned (work_id, person_id, imdb_id, wikidata_id): no new search is made when an id is given. Ambiguous or similar names return "
        "alternatives, not data. The catalogue is incomplete (recent works especially): an empty result does not prove absence."
        + (" Results carry identity_level (verified, rule_based, uncertain): never present rule_based or uncertain identities as certain." if v3 else "")
        + " operation=sql runs ONE SELECT with ? placeholders and a LIMIT on these views only: " + views_summary(policy)
    )


_DESCRIPTION = description_for(POLICY)


# With the original-language filter (experimental) the planner schema has to stay under 4,100 characters. This is the shorter wording of the
# `operation` description for that variant only; the plain schema keeps the model's own wording (its hash is pinned by the tests).
FLAGGED_OPERATION_DESCRIPTION = (
    "find_work/find_person: identify. work_card: facts. filmography: of `person`. cast/crew: of a work. collaborations: `person`, `person_b` (null: top partners). "
    "awards: of a work, person or `award`. series: `season` episodes (dates: tvmaze_search). companies/franchise: of a work or name. relations: source, order. "
    "ratings: audience ratings (no work: best rated). movielens: `ml_mode`. awards_ranking: works by awards WON, never sql (`person` = with, `exclude_person` = not). "
    "compare: `titles`. provenance: ids, identity. sql: one SELECT on the views."
)


# Flagged variant only: shorter wording of a few fields, to make room for `rating` under the planner limit (same meaning, same fields).
FLAGGED_FIELD_DESCRIPTIONS = {
    "role": "Role of `person` or crew; null = any.",
    "genre": "MovieLens genre (Action, Sci-Fi...).",
    "type": "film (incl. shorts, TV films) or series. Films only: film (ratings, by_tag: else both).",
    "ml_mode": "movielens mode (the values are listed).",
    "original_language": "ORIGINAL (not spoken) language, ISO 639-1: de, it. Not for single works.",
    "year": "Release year, if given.", "director": "Director, if given.", "birth_year": "Birth year, if given.",
    "imdb_id": "IMDb title id, if given or from a step.", "min_votes": "Min votes (ratings 1000, movielens 50).",
}


def planner_schema(original_language: bool = False) -> dict[str, Any]:
    """`CinemaSqlInput` JSON schema for the planner, compacted (no field titles, no `anyOf null`, no null defaults): validation uses the model.
    `original_language` (experimental, schema-5 file) is part of it only when the flag is on, so the planner prompt is unchanged without the flag."""
    schema = CinemaSqlInput.model_json_schema()
    schema.pop("description", None)
    schema.pop("title", None)
    props = {}
    for name, prop in schema["properties"].items():
        if name in {"original_language", "rating", "min_awards", "exclude_person", "titles"} and not original_language:
            continue
        if name == "operation" and not original_language:
            prop = {**prop, "enum": [v for v in prop["enum"] if v not in {"awards_ranking", "compare"}]}  # the operation exists only with the flag: the plain schema is byte-identical
        if name == "operation" and original_language:
            prop = {**prop, "description": FLAGGED_OPERATION_DESCRIPTION}  # the same operations, shorter wording: the flagged schema must stay under the planner limit
        if name in FLAGGED_FIELD_DESCRIPTIONS and original_language:
            prop = {**prop, "description": FLAGGED_FIELD_DESCRIPTIONS[name]}
        drop = {"title", "minimum", "maximum", "minLength", "maxLength", "maxItems", "exclusiveMinimum"}  # the model validates these; the planner need not read them
        prop = {k: v for k, v in prop.items() if k not in drop and (k != "default" or v is not None)}
        if "anyOf" in prop:
            options = [o for o in prop["anyOf"] if o != {"type": "null"}]
            prop.pop("anyOf")
            if len(options) == 1:
                prop.update(options[0])
        if original_language:  # flagged variant only: the bounds that the merge of `anyOf` brought back are validated by the model, not read by the planner
            prop = {k: v for k, v in prop.items() if k not in drop | {"minItems"}}
        if name == "params":
            prop["items"] = {}  # free scalars: the model validates the types
        if original_language:  # flagged variant only: the bounds that the merge of `anyOf` brought back are validated by the model, not read by the planner
            prop = {k: v for k, v in prop.items() if k not in drop | {"minItems"}}
        props[name] = prop
    schema["properties"] = props
    return _without_titles(schema)


def _without_titles(node: Any) -> Any:
    """Drop the `title` ANNOTATIONS (a string) at every depth; a property that is itself called `title` (a dict) stays."""
    if isinstance(node, dict):
        return {k: _without_titles(v) for k, v in node.items() if not (k == "title" and isinstance(v, str))}
    if isinstance(node, list):
        return [_without_titles(v) for v in node]
    return node


def _public(entity: dict[str, Any] | None) -> dict[str, Any] | None:
    """What the model sees of an entity: without the Wikipedia page title (it is for the link the interface shows, not for the answer)."""
    return {k: v for k, v in entity.items() if k != "wikipedia_it"} if entity else entity


def _note_list(codes: list[str]) -> list[dict[str, str]]:
    seen: list[str] = []
    for c in codes:
        if c in NOTES and c not in seen:
            seen.append(c)
    return [{"code": c, "text": NOTES[c]} for c in seen]


def _identity_notes(op: OpResult) -> list[str]:
    """Notes for works whose identification is not `verified` (schema 3): in the subject, the alternatives and the listed works."""
    entities = [op.subject or {}, *op.candidates]
    for value in op.data.values():
        if isinstance(value, list):
            entities += [v for v in value if isinstance(v, dict)]
            for v in value:
                if isinstance(v, dict):
                    entities += [m for m in v.get("members", []) if isinstance(m, dict)]
    levels = {e.get("identity_level") for e in entities}
    return (["identity_rule_based"] if "rule_based" in levels else []) + (["identity_uncertain"] if "uncertain" in levels else [])


def _summary(operation: str, status: str, reason: str | None) -> str:
    return (f"cinema_sql {operation}: {status}" + (f" ({reason})" if reason else "") + ". The local catalogue is incomplete, so this does not prove "
            f"the entity or the data do not exist; one step to {FALLBACKS.get(operation, 'tmdb_search')} can check.")


SQL_RETRY_ERRORS = {"execution_failed", "plan_rejected", "timeout"}
_SQL_HINTS = {
    "too_many_joins": "Replace joins with IN (SELECT ...) or EXISTS subqueries, or split the question in steps.",
    "too_complex": "Split the question in simpler steps.",
    "too_deep": "Use fewer nested subqueries or split the question in steps.",
    "too_many_branches": "Use fewer UNION branches or split the question in steps.",
    "column_not_allowed": "Read only the columns listed for each view in the tool description (v_person has no birth_count, for example).",
    "plan_rejected": "Filter on work_id, person_id or role first and join on those columns; or split the question in steps.",
    "timeout": "Filter by year, role or kind first, avoid OR/LIKE on the whole of v_work, or split the question in steps.",
}


def _sql_failure_summary(error: str, message: Any) -> str:
    code = error.split(":", 1)[-1]
    reason = f" {message}" if isinstance(message, str) and message else ""
    hint = _SQL_HINTS.get(code, "Check the views and columns in the tool description.")
    return (f"cinema_sql sql FAILED ({error}).{reason} {hint} Do NOT give up and do not answer with a generic failure: correct the statement ONCE, or decompose the question "
            "(e.g. one query per condition on work_id or person_id, using ids from results already obtained, then intersect the ids in a last step) with different arguments. "
            "A column the views do not have (e.g. an episode count) must be declared missing, not guessed.")


def _failure(query: str, error: str, *, operation: str | None = None, calls: list[dict[str, Any]] | None = None, **details: Any) -> dict[str, Any]:
    result = {
        "query": query,
        "chunks": [],
        "outcome": tool_outcome(OUTCOME_ERROR, error),
        "metadata": {"cinema_db": {"status": "error", "error": error, **details}},
        "trace": build_trace(operation=operation or "unknown", status="error", reason=error, calls=calls or [], subject=None, rows=None),
    }
    if error in {"db_missing", "policy_mismatch"} or (operation in {"compare", "awards", "awards_ranking"} and error != "invalid_request"):  # the local step cannot answer: an online tool can still do it
        result[RESULT_FOLLOW_UP] = {"available": True, "reasons": [error], "summary": _summary(operation or "unknown", "error", error)}
    elif error == "failure_limit":  # the planner stops trying free SQL: the limit is declared, at most one external step
        result[RESULT_FOLLOW_UP] = {"available": True, "reasons": [error], "summary": "cinema_sql stopped after repeated failures: this question (an intersection across large views) does not fit the local schema within the time limits. "
                                    "Do NOT write more SQL for it. Answer with what the earlier steps established, say plainly that the local database cannot answer the rest, and use at most one external step for a part it can really answer."}
    elif error.startswith("rejected:") or error in SQL_RETRY_ERRORS:  # a free SQL statement failed: the planner gets the reason and may fix or split it ONCE
        result[RESULT_FOLLOW_UP] = {"available": True, "reasons": [error], "summary": _sql_failure_summary(error, details.get("message"))}
    elif error == "invalid_request":  # the arguments broke a rule of the tool: the planner may correct them ONCE (the rule is in the summary) or go to an external tool
        rules = "; ".join(f"{e['field']}: {e.get('rule') or e['problem']}" for e in details.get("errors", []))
        result[RESULT_FOLLOW_UP] = {"available": True, "reasons": [error], "summary": f"cinema_sql refused the arguments ({rules}). Correct them once following the tool schema, or use the matching external tool; do not repeat the same arguments."}
    return result


@dataclass(kw_only=True)
class CinemaSqlTool:
    """Read-only local cinema database tool. A connection lives only for one run (it is opened read-only and immutable, ~10 ms), so threads never share one."""

    config: CinemaDbConfig
    policy: Policy | None = None  # None = the policy of the database file (schema 2 or 3); tests may give one
    name: str = CINEMA_SQL_TOOL_NAME
    description: str = ""
    input_schema: dict[str, Any] | None = None
    schema: int = field(init=False, default=2)
    movielens: bool = field(init=False, default=False)
    original_language: bool = field(init=False, default=False)  # experimental filter, only on a schema-5 file with the flag
    _budgets: TurnBudgets = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._budgets = TurnBudgets(self.config.max_queries_per_turn)
        if self.policy is None:
            self.policy = policy_for_version(schema_version_of(self.db_path))
        self.schema = schema_of_policy(self.policy)
        self.movielens = has_movielens(self.policy)  # schema 4: MovieLens films, genres and tags are in the file
        self.original_language = bool(self.config.original_language)
        if self.original_language and not has_original_language(self.policy):
            raise ValueError("cinema_db original_language needs a schema-5 file (v_work_original_language)")
        if self.input_schema is None:
            self.input_schema = planner_schema(original_language=self.original_language)
        if not self.description:
            self.description = description_for(self.policy)

    @property
    def supports_compare(self) -> bool:
        """Read from the contract the planner is given: the schema of a tool without `compare` does not list it."""
        return "compare" in self.input_schema["properties"]["operation"]["enum"]

    def confine(self, arguments: dict[str, Any], works: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Optional tool contract used by the orchestrator: the same step asked only about `works` (see `scoped.confine`)."""
        return confine(arguments, works, can_compare=self.supports_compare)

    @property
    def db_path(self) -> Path:
        path = Path(self.config.db_path)
        return path if path.is_absolute() else ROOT / path

    def run(
        self,
        *,
        query: str,
        params: dict[str, Any] | None = None,
        conversation_history: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        result = self._execute(query=query, params=params)
        body = result["metadata"]["cinema_db"]
        if steps := awards_fallback(params or {}, query or str((params or {}).get("query") or ""), body):
            result[RESULT_NEXT_STEPS] = steps
            result.pop(RESULT_FOLLOW_UP, None)  # the step is already decided: the planner is not asked for it
        return result

    def _execute(self, *, query: str, params: dict[str, Any] | None) -> dict[str, Any]:
        arguments = dict(params or {})
        arguments.pop(TOOL_PARAM_TURN_LANGUAGE, None)  # ids and names do not depend on the language of the turn
        turn_id = arguments.pop(TOOL_PARAM_TURN_ID, None)
        if query:
            arguments["query"] = query
        try:
            request = CinemaSqlInput.model_validate(arguments)
        except ValidationError as exc:
            return _failure(query, "invalid_request", errors=describe_validation_errors(exc))
        if request.original_language is not None and not self.original_language:  # the planner never sees the field without the flag; a direct call is refused
            return _failure(request.query, "original_language_unavailable", operation=request.operation)
        if request.operation == "awards_ranking" and not self.original_language:  # same gate: the planner never sees the operation without the flag
            return _failure(request.query, "ranking_unavailable", operation=request.operation)
        if (request.operation == "compare" or request.exclude_person is not None or request.titles is not None) and not self.original_language:
            return _failure(request.query, "ranking_unavailable", operation=request.operation)
        if request.min_awards is not None and not self.original_language:
            return _failure(request.query, "ranking_unavailable", operation=request.operation)
        if request.rating is not None and not self.original_language:  # same gate as the original-language filter: the planner never sees the field without the flag
            return _failure(request.query, "rating_unavailable", operation=request.operation)
        if self.original_language and request.operation == "sql":  # EXPERIMENTAL: free SQL may not read the work-language relations (see experimental.py)
            try:
                read = validate(request.sql or "", list(request.params or []), self.policy).views
            except CinemaSqlError:  # not a valid statement: the normal path below refuses it with its own code
                read = ()
            if blocked_language_relations(read):
                return _failure(request.query, "original_language_blocked", operation="sql", message="Use an operation with original_language instead of free SQL to filter by the original language.")
        limit = min(request.limit or self.config.default_limit, MAX_LIMIT)
        try:
            guarded = open_database(self.db_path, self.policy)
        except CinemaSqlError as exc:
            return _failure(request.query, exc.code, operation=request.operation)
        session = Session(guarded, self._budgets.for_turn(turn_id), schema=self.schema, movielens=self.movielens)
        try:
            outcome = OPERATIONS[request.operation](request, session, limit)
        except SqlRejected as exc:  # the rule that failed, never the SQL: the planner may fix it once
            return _failure(request.query, f"rejected:{exc.code}", operation=request.operation, calls=session.calls, message=str(exc))
        except CinemaSqlError as exc:
            return _failure(request.query, exc.code, operation=request.operation, calls=session.calls, **({"message": str(exc)} if exc.code in SQL_RETRY_ERRORS else {}))
        finally:
            session.close()
        if (request.operation == "compare" or request.exclude_person is not None or request.titles is not None) and not self.original_language:
            return _failure(request.query, "ranking_unavailable", operation=request.operation)
        return self._result(request, outcome, session.calls)

    def _result(self, request: CinemaSqlInput, op: OpResult, calls: list[dict[str, Any]]) -> dict[str, Any]:
        if op.status == ERROR:
            return _failure(request.query, op.reason or "error", operation=request.operation, calls=calls)
        body: dict[str, Any] = {"status": op.status, "operation": request.operation, "queries": len(calls)}
        if op.reason:
            body["reason"] = op.reason
        if op.subject:
            body["subject"] = _public(op.subject)
        if op.candidates:
            body["candidates"] = [_public(c) for c in op.candidates]
            body["omitted_candidates"] = op.omitted
        if op.data:
            body.update(op.data)
        if op.total is not None:
            body["total"] = op.total
        if op.status == OK_STATUS and (op.total is not None or op.shown or op.truncated):  # identification returns no list
            body["shown"] = op.shown
            body["truncated"] = op.truncated
        body["notes"] = _note_list(op.notes + _identity_notes(op))
        fields, gaps = assess(request.operation, status=op.status, reason=op.reason, data=op.data, total=op.total, shown=op.shown, truncated=op.truncated, subject=op.subject)
        body["reliability"] = fields
        result: dict[str, Any] = {
            "query": request.query,
            "chunks": [],
            "outcome": tool_outcome(OUTCOME_OK) if op.status == OK_STATUS else tool_outcome(OUTCOME_EMPTY, op.reason or op.status),
            "metadata": {"cinema_db": body},
            "trace": build_trace(operation=request.operation, status=op.status, reason=op.reason, calls=calls, subject=op.subject, rows=op.shown if op.status == OK_STATUS else 0,
                                 candidates=op.candidates, omitted=op.omitted, total=op.total, truncated=op.truncated, notes=[n["code"] for n in body["notes"]], reliability=fields),
        }
        if op.status in {"empty", "not_found", "unverified"}:  # an ambiguous request is for the user to settle, not for another tool
            result[RESULT_FOLLOW_UP] = {"available": True, "reasons": [op.reason or op.status], "summary": _summary(request.operation, op.status, op.reason)}
        elif op.status == OK_STATUS and (worth := offer(gaps, request.query)):  # a field the request asks about is not verified: ONE step may complete it
            result[RESULT_FOLLOW_UP] = {"available": True, "reasons": [f"data_gap:{g['field']}" for g in worth], "summary": follow_up_summary(request.operation, worth)}
        return result

