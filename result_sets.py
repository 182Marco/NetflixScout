"""The lists a turn showed, as `ResultSet`s (pure functions, no I/O, no tool or channel imports).

`extract_result_sets(calls)` reads the tool results of ONE turn (`{tool, arguments, result}` as the orchestrator keeps
them) and returns one set per list the user was given: `cinema_sql` ranking and list operations, the film RAG
(`metadata.films`), the series RAG (`metadata.series_rag.items`) and the cards of `tmdb_search` (`tmdb_calls.data.items`).
Only what the source states is copied: a field the source does not give stays empty (a set-level filter such as
`original_language` is kept in `filters`, not pushed into the items). `push_sets` keeps the last `MAX_SETS` sets.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from turn import STEP_TMDB_CALLS, ResultItem, ResultSet, split_title

MAX_SETS = 4
MAX_ITEMS = 50
# Arguments of a tool call worth remembering as "what made this list".
_FILTER_ARGS = ("original_language", "year_from", "year_to", "type", "award", "min_awards", "role", "genre", "tag", "ml_mode", "person", "title")
# cinema_sql data key -> kind of the items it holds (list operations only; identification results are not lists).
_CINEMA_LISTS = {"ranking": None, "works": None, "movies": "movie", "shared_works": None}


def _rows(raw: Any) -> list[dict[str, Any]]:
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _year(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and len(value) >= 4 and value[:4].isdigit():
        return int(value[:4])
    return None


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _first(value: Any) -> str | None:
    if isinstance(value, list):
        return _text(value[0]) if value else None
    return _text(value)


def _joined(value: Any) -> str | None:
    """All the countries a source gave, as one text ("Stati Uniti; Germania"): a co-production is not American only because the first name is."""
    if isinstance(value, list):
        return "; ".join(t for v in value if (t := _text(v))) or None
    return _text(value)


def _filters(arguments: Any) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    return {k: args[k] for k in _FILTER_ARGS if args.get(k) not in (None, "", [])}


def _item(n: int, row: dict[str, Any], **extra: Any) -> ResultItem | None:
    title = _text(row.get("title"))
    if not title:
        return None
    return ResultItem(n=n, title=title, original_title=_text(row.get("original_title")), year=_year(row.get("year") or row.get("release_date")), **extra)


def _kind_of(type_: Any, default: str) -> str:
    return "series" if type_ in ("series", "tv", "tv_series", "episode", "season") else default


def _cinema_sets(arguments: Any, result: dict[str, Any]) -> list[tuple[str, str | None, list[ResultItem]]]:
    body = (result.get("metadata") or {}).get("cinema_db")
    if not isinstance(body, dict) or body.get("status") != "ok":
        return []
    out: list[tuple[str, str | None, list[ResultItem]]] = []
    args = arguments if isinstance(arguments, dict) else {}
    for key, fixed_kind in _CINEMA_LISTS.items():
        rows = _rows(body.get(key))
        items = [it for i, r in enumerate(rows[:MAX_ITEMS], start=1)
                 if (it := _item(i, r, work_id=_int(r.get("work_id")), imdb_id=_text(r.get("imdb_id")), tmdb_id=_int(r.get("tmdb_id"))))]
        if items:
            kind = fixed_kind or _kind_of(args.get("type") or body.get("type"), "movie")
            out.append((kind, None, items))
    people = _rows(body.get("cast")) + _rows(body.get("collaborators"))
    items = [ResultItem(n=i, title=name, person_id=_int(r.get("person_id")))
             for i, r in enumerate(people[:MAX_ITEMS], start=1) if (name := _text(r.get("name") or r.get("person_name") or r.get("person")))]
    if items:
        out.append(("person", None, items))
    return out


def _avoided_countries(result: dict[str, Any]) -> list[str]:
    """The hard country exclusions the RAG search carried, read from its trace (`signals.avoid_countries`); [] when none."""
    for step in result.get("trace") or []:
        data = step.get("data") if isinstance(step, dict) else None
        signals = data.get("signals") if isinstance(data, dict) else None
        if isinstance(signals, dict):
            found = signals.get("avoid_countries") or (signals.get("filters") or {}).get("avoid_countries")
            if isinstance(found, list) and found:
                return [str(c) for c in found if str(c).strip()]
    return []


def _film_rag_sets(result: dict[str, Any]) -> list[tuple[str, str | None, list[ResultItem]]]:
    rows = _rows((result.get("metadata") or {}).get("films"))
    items = [it for i, r in enumerate(rows[:MAX_ITEMS], start=1)
             if (it := _item(i, r, imdb_id=_text(r.get("imdb_id")), director=_first(r.get("directors")), country=_joined(r.get("countries")),
                                   genres=_joined(r.get("genres"))))]
    return [("movie", None, items)] if items else []


def _series_rag_sets(result: dict[str, Any]) -> list[tuple[str, str | None, list[ResultItem]]]:
    body = (result.get("metadata") or {}).get("series_rag")
    rows = _rows(body.get("items")) if isinstance(body, dict) else []
    items = [it for i, r in enumerate(rows[:MAX_ITEMS], start=1)
             if (it := _item(i, r, imdb_id=_text(r.get("imdb_id")), country=_joined(r.get("countries"))))]
    return [("series", None, items)] if items else []


def _tmdb_sets(result: dict[str, Any]) -> list[tuple[str, str | None, list[ResultItem]]]:
    cards: list[dict[str, Any]] = []
    for step in result.get("trace") or []:
        if isinstance(step, dict) and step.get("kind") == STEP_TMDB_CALLS:
            cards += _rows((step.get("data") or {}).get("items"))
    out = []
    for media, kind in (("movie", "movie"), ("tv", "series")):
        rows = [c for c in cards if c.get("media_type") == media]
        items = [it for i, r in enumerate(rows[:MAX_ITEMS], start=1)
                 if (it := _item(i, r, tmdb_id=_int(r.get("id")), original_language=_text(r.get("original_language"))))]
        if items:
            out.append((kind, None, items))
    return out


def extract_result_sets(calls: list[dict[str, Any]], *, turn_index: int = 1) -> list[ResultSet]:
    """The sets of one turn, in the order the tools ran; `set_id` is `T<turn>.<n>` (stable and unique in a conversation)."""
    sets: list[ResultSet] = []
    for call in calls:
        tool, arguments, result = call.get("tool"), call.get("arguments"), call.get("result")
        if not isinstance(result, dict) or (result.get("outcome") or {}).get("status") == "error":
            continue
        if tool == "cinema_sql":
            found = _cinema_sets(arguments, result)
        elif tool == "rag_search":
            found = _film_rag_sets(result)
        elif tool == "series_rag_search":
            found = _series_rag_sets(result)
        elif tool == "tmdb_search":
            found = _tmdb_sets(result)
        else:
            continue
        operation = arguments.get("operation") if isinstance(arguments, dict) else None
        for kind, _unused, items in found:
            sets.append(ResultSet(set_id=f"T{turn_index}.{len(sets) + 1}", kind=kind, source_tool=str(tool), operation=operation if isinstance(operation, str) else None,
                                  filters={**_filters(arguments), **({"avoid_countries": avoided} if (avoided := _avoided_countries(result)) and tool in RESTRICTABLE_TOOLS else {})},
                                  items=items))
    return sets


def push_sets(queue: list[ResultSet], new: list[ResultSet], *, limit: int = MAX_SETS) -> list[ResultSet]:
    """The queue after a turn: a turn without lists leaves it as it was; otherwise the newest `limit` sets, oldest dropped first."""
    return [*queue, *new][-limit:] if new else list(queue)


def next_turn_index(queue: list[ResultSet]) -> int:
    """The index the next turn's set ids start from: one more than the highest `T<n>.` in the queue (ids stay unique while older sets leave)."""
    seen = [int(sid[1:].split(".")[0]) for rs in queue if (sid := rs.set_id).startswith("T") and sid[1:].split(".")[0].isdigit()]
    return max(seen, default=0) + 1


def sets_block(queue: list[ResultSet]) -> str:
    """The planner's view of the queue, newest set last; empty when there is none (the prompt is then exactly as it was). Ids are for the planner and the
    guard (a tool takes `work_id`/`imdb_id`), never for the answer."""
    if not queue:
        return ""
    lines = ["Lists the user was shown in earlier turns (set id, source, filters; items numbered as shown):"]
    for rs in queue:
        filters = ", ".join(f"{k}={v}" for k, v in rs.filters.items())
        lines.append(f"[{rs.set_id}] {rs.kind} from {rs.source_tool}{'/' + rs.operation if rs.operation else ''}" + (f"; {filters}" if filters else ""))
        for it in rs.items:
            ids = ", ".join(f"{k}={v}" for k, v in (("work_id", it.work_id), ("person_id", it.person_id), ("imdb_id", it.imdb_id), ("tmdb_id", it.tmdb_id)) if v is not None)
            extra = ", ".join(v for v in (it.director and f"dir. {it.director}", it.country, it.original_language) if v)
            lines.append(f"  {it.n}. {it.title}" + (f" ({it.year})" if it.year else "") + (f" [{extra}]" if extra else "") + (f" {{{ids}}}" if ids else ""))
    return "\n".join(lines) + "\n" + SCOPE_RULE


# ---- the planner's `scope` ---------------------------------------------------------------------------------------------------------
STRICT_SUBSET = "strict_subset"
SEED_EXPANSION = "seed_expansion"
REPLACE = "replace"
SCOPE_MODES = (STRICT_SUBSET, SEED_EXPANSION, REPLACE)
# Simple criteria the code can evaluate on the metadata already in the items (a closed list: the planner never writes code or SQL).
FILTER_FIELDS = {"year": int, "original_language": str, "country": str, "director": str}
FILTER_OPS = ("eq", "ne", "gt", "gte", "lt", "lte")

SCOPE_RULE = (
    "Se la richiesta riguarda questi elenchi aggiungi al JSON la chiave scope: {\"mode\": ..., \"set_id\": ..., \"picks\": [numeri], \"filter\": {...}}. "
    "Decidi dalla RISPOSTA che l'utente si aspetta. "
    "(1) mode strict_subset: la risposta sta TUTTA dentro l'elenco, cioè l'utente chiede di scegliere, ordinare, filtrare, confrontare, valutare o descrivere elementi che "
    "l'elenco già contiene («tra questi quale ha la scenografia più bella», «di questi il più recente», «il terzo di cosa parla», «quelli prima del 1980», «confronta il primo e l'ultimo»). "
    "Non cercare altri titoli; picks = i numeri degli elementi, solo se la richiesta ne indica alcuni; filter solo per un criterio semplice sui dati già in elenco: "
    "{\"field\": year|original_language|country|director, \"op\": eq|ne|gt|gte|lt|lte, \"value\": ...}. "
    "(2) mode seed_expansion: gli elementi sono il PUNTO DI PARTENZA di una nuova ricerca («simili a questi», «altri film dello stesso regista», «come questi ma più recenti»); "
    "il risultato può uscire dall'elenco. "
    "(3) NESSUNO scope quando l'utente vuole ciò che l'elenco NON ha: più titoli di quelli elencati («dimmene almeno 10», «dimmene altri 5», «ne voglio altri», «ce ne sono altri?»), un titolo che manca o una versione diversa "
    "(«mi hai proposto X vecchio e non quello con Al Pacino», «non c'è Heat», «perché manca Casinò?»), una lista più lunga o diversa, una lamentela su cosa l'elenco non contiene. "
    "Una protesta o una richiesta di aggiungere NON è una selezione dentro l'elenco: è una nuova ricerca, e in standalone_query riporta il titolo o il vincolo che l'utente dice mancare. "
    "(2b) mode replace: l'utente chiede di SOSTITUIRE uno o più elementi dell'elenco con altri («sostituisci il terzo con un altro genere», «cambiami il secondo, è una commedia»): "
    "picks = i numeri degli elementi da sostituire (obbligatori), nessun filter; è una nuova ricerca di UN titolo per ogni posto, che esclude il genere degli elementi tolti e "
    "eredita le esclusioni dell'elenco (per esempio i paesi evitati). In standalone_query scrivi SOLO i vincoli rimasti (anno, paese, formato) e il genere o il tratto nuovo richiesto: "
    "NON riportare tema, trama o parole chiave dei titoli sostituiti, né il tema dell'elenco di partenza (sono ciò che l'utente non vuole più); k_finale lo imposta il codice. "
    "set_id è l'identificativo COMPLETO di uno di quelli elencati sopra (per esempio T1.1), mai un altro e mai scritto a memoria. "
    "Senza riferimento agli elenchi non scrivere scope."
)


@dataclass(frozen=True)
class ScopeFilter:
    field: str
    op: str
    value: int | str


@dataclass(frozen=True)
class Scope:
    mode: str
    set_id: str
    picks: tuple[int, ...] = ()
    filter: ScopeFilter | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode, "set_id": self.set_id}
        if self.picks:
            out["picks"] = list(self.picks)
        if self.filter:
            out["filter"] = {"field": self.filter.field, "op": self.filter.op, "value": self.filter.value}
        return out


def _parse_filter(raw: Any) -> ScopeFilter | None:
    if not isinstance(raw, dict) or raw.get("field") not in FILTER_FIELDS or raw.get("op") not in FILTER_OPS:
        return None
    kind, value = FILTER_FIELDS[raw["field"]], raw.get("value")
    if kind is int:
        value = int(value) if isinstance(value, str) and value.strip().isdigit() else value
        ok = isinstance(value, int) and not isinstance(value, bool)
    else:
        value = value.strip().lower() if isinstance(value, str) else value
        ok = isinstance(value, str) and bool(value) and raw["op"] in ("eq", "ne")
    return ScopeFilter(raw["field"], raw["op"], value) if ok else None


def parse_scope(payload: Any, queue: list[ResultSet]) -> tuple[Scope | None, str | None]:
    """The planner's `scope` checked against the queue. Returns (scope, None), (None, None) when it declared none, or (None, reason) when it was rejected
    (unknown mode or set, picks outside the set, a filter or picks on seed_expansion): a rejected scope is dropped, never repaired. A filter that does
    not pass is dropped alone, the rest stays. Pure."""
    raw = payload.get("scope") if isinstance(payload, dict) else None
    if not raw:
        return None, None
    if not queue:
        return None, "no_sets"
    if not isinstance(raw, dict) or raw.get("mode") not in SCOPE_MODES:
        return None, "unknown_mode"
    wanted = str(raw.get("set_id") or "").strip().upper()
    target = next((rs for rs in queue if rs.set_id.upper() == wanted), None)
    if target is None and wanted:  # the turn without the list number ("T1") names one set only when the turn made exactly one: never a guess between several
        same_turn = [rs for rs in queue if rs.set_id.upper().startswith(wanted + ".")]
        target = same_turn[0] if len(same_turn) == 1 else None
    if target is None:
        return None, "unknown_set"
    picks_raw = raw.get("picks") or []
    numbers = {it.n for it in target.items}
    if not isinstance(picks_raw, list) or not all(isinstance(p, int) and not isinstance(p, bool) and p in numbers for p in picks_raw):
        return None, "invalid_picks"
    picks = tuple(dict.fromkeys(picks_raw))
    if raw["mode"] == REPLACE and not picks_raw:
        return None, "invalid_picks"          # nothing to replace: a replacement without a position is a plain new search
    flt = _parse_filter(raw.get("filter")) if raw["mode"] == STRICT_SUBSET else None
    return Scope(raw["mode"], target.set_id, picks, flt), None


# ---- strict_subset: what the scope allows ------------------------------------------------------------------------------------------
# The two RAGs search the whole catalogue; under strict_subset they run only with the orchestrator's `restrict_to` (`restrict_payload`), and only on a list of
# the kind they serve.
RESTRICTABLE_TOOLS = {"rag_search": "movie", "series_rag_search": "series"}
BLOCKED_BY_SCOPE = "blocked_by_scope"
def _norm(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.replace("ß", "ss").replace("ẞ", "ss")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", folded).strip()


def _same_title(ref: str, year: int | None, item: ResultItem) -> bool:
    """Titles are compared without disambiguators; two known years more than one apart are two different works."""
    ref_name, ref_year = split_title(ref)
    year = year or ref_year
    if year and item.year and abs(year - item.year) > 1:
        return False
    ref_n = _norm(ref_name)
    for name in (item.title, item.original_title):
        n = _norm(split_title(name)[0]) if name else ""
        if len(n) >= 3 and len(ref_n) >= 3 and (ref_n == n or f" {n} " in f" {ref_n} " or f" {ref_n} " in f" {n} "):
            return True
    return False


def _value(item: ResultItem, source: ResultSet, field: str) -> Any:
    own = getattr(item, field, None)
    if own not in (None, ""):
        return own
    if field == "original_language":  # the set was built WITH this filter (awards_ranking original_language=de): every item satisfies it
        return source.filters.get("original_language")
    return None


_COUNTRY_ALIASES = {"stati uniti d america": "stati uniti", "usa": "stati uniti", "us": "stati uniti", "u s a": "stati uniti", "united states": "stati uniti",
                    "united states of america": "stati uniti", "uk": "regno unito", "united kingdom": "regno unito", "gran bretagna": "regno unito"}


def _country_key(name: str) -> str:
    key = _norm(name)
    return _COUNTRY_ALIASES.get(key, key)


def _holds_country(flt: ScopeFilter, value: Any) -> bool | None:
    """`value` may list several countries ("A; B"): eq = one of them is the wanted country, ne = none is. Spellings of one country (Stati Uniti / USA) are one."""
    mine = {_country_key(c) for c in str(value).split(";") if _country_key(c)}
    wanted = _country_key(str(flt.value))
    if not mine or not wanted:
        return None
    return (wanted in mine) if flt.op == "eq" else (wanted not in mine) if flt.op == "ne" else None


def _holds(flt: ScopeFilter, value: Any) -> bool | None:
    if value in (None, ""):
        return None  # unknown: the data does not say
    if flt.field == "country":
        return _holds_country(flt, value)
    if isinstance(flt.value, int):
        if not isinstance(value, int):
            return None
        a, b = value, flt.value
    else:
        a, b = _norm(str(value)), _norm(str(flt.value))
        if flt.field == "director":
            return (b in a) if flt.op == "eq" else (b not in a)
    return {"eq": a == b, "ne": a != b, "gt": a > b, "gte": a >= b, "lt": a < b, "lte": a <= b}[flt.op]


@dataclass(frozen=True)
class ScopeItems:
    """The items a strict_subset leaves, and why the others are out. `unknown` = the filter field is missing for them (not a match, not a miss)."""

    items: tuple[ResultItem, ...]
    kind: str
    total: int
    picked: int
    unknown: int
    filtered_out: int


def scope_items(scope: Scope, queue: list[ResultSet]) -> ScopeItems:
    source = next((rs for rs in queue if rs.set_id == scope.set_id), None)
    if source is None:
        return ScopeItems((), "", 0, 0, 0, 0)
    chosen = [it for it in source.items if not scope.picks or it.n in scope.picks]
    kept, unknown = [], 0
    for it in chosen:
        verdict = _holds(scope.filter, _value(it, source, scope.filter.field)) if scope.filter else True
        if verdict is None:
            unknown += 1
        elif verdict:
            kept.append(it)
    return ScopeItems(tuple(kept), source.kind, len(source.items), len(chosen), unknown, len(chosen) - len(kept) - unknown)


_ID_KEYS = ("work_id", "imdb_id", "tmdb_id")


def _references(arguments: dict[str, Any]) -> list[dict[str, Any]] | None:
    """The works a step is about, one dict per work, from the argument contract every tool shares: a list in `requests` or `titles` (entries: a title or a
    dict), else the arguments themselves; a work is named by `title`/`topic` (with `year`) or an id. None when some entry names no work (a discovery step)."""
    listed = arguments.get("requests") or arguments.get("titles")
    refs = []
    for entry in listed if isinstance(listed, list) else [arguments]:
        source = {"title": entry} if isinstance(entry, str) else entry if isinstance(entry, dict) else {}
        ref = {k: source[k] for k in _ID_KEYS if source.get(k) is not None}
        title = next((source[k] for k in ("title", "topic") if isinstance(source.get(k), str) and source[k].strip()), None)
        if title:
            ref.update(title=title, year=_int(source.get("year")))
        refs.append(ref)
    return refs if refs and all(refs) else None


def check_scope_step(scope: Scope, allowed: ScopeItems, tool: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    """Whether a step may run under strict_subset: a RAG of the list's kind (it is confined), or a step naming works that are ALL in the allowed items. Pure."""
    if not allowed.items:
        return False, "empty_set"
    if tool in RESTRICTABLE_TOOLS:
        return (True, "") if RESTRICTABLE_TOOLS[tool] == allowed.kind else (False, "wrong_kind")
    refs = _references(arguments if isinstance(arguments, dict) else {})
    if refs is None:
        return False, "no_work_named"
    for ref in refs:
        if not any(
            any(ref.get(k) is not None and ref[k] == getattr(it, k) for k in _ID_KEYS) or (ref.get("title") and _same_title(ref["title"], ref.get("year"), it))
            for it in allowed.items
        ):
            return False, "outside_the_set"
    return True, ""


def scoped_works(allowed: ScopeItems) -> list[dict[str, Any]]:
    """The allowed items as a tool's `confine` receives them: bare title, year and the local work id when the list carries it."""
    return [{"title": split_title(it.title)[0], "year": it.year, "work_id": it.work_id} for it in allowed.items]


def scope_block(scope: Scope, allowed: ScopeItems, source: ResultSet | None) -> str:
    """Text for the final answer under strict_subset: the only items that may be presented, what the local filter did, and the rule on missing data. Italian
    like the other rules of the final prompt."""
    lines = ["Ambito della richiesta: SOLO gli elementi dell'elenco mostrato prima (nessun altro titolo può essere presentato come risultato)."]
    if scope.filter:
        f = scope.filter
        lines.append(f"Filtro applicato dal sistema sui dati già in elenco: {f.field} {f.op} {f.value}. Elementi dell'elenco: {allowed.total}; scelti: {allowed.picked}; "
                     f"corrispondenti: {len(allowed.items)}; non corrispondenti: {allowed.filtered_out}; dato assente per quel campo (non verificabile): {allowed.unknown}.")
    if allowed.items:
        lines.append("Elementi ammessi: " + "; ".join(f"{it.n}. {it.title}" + (f" ({it.year})" if it.year else "") for it in allowed.items))
    else:
        lines.append("Nessun elemento dell'elenco soddisfa la richiesta: dillo chiaramente, senza proporre elementi che non corrispondono né titoli fuori elenco.")
    if source and source.filters:
        lines.append("L'elenco era stato costruito con: " + ", ".join(f"{k}={v}" for k, v in source.filters.items()) + ".")
    lines.append("Se i dati non bastano per ciò che l'utente chiede (per esempio un giudizio di qualità o di merito, che nessuna fonte qui contiene), dichiara il limite dei dati: "
                 "non promuovere nessun elemento a «corrispondenza» e non sostituirlo con titoli fuori elenco.")
    return "\n".join(lines)


def restrict_payload(allowed: ScopeItems) -> dict[str, Any]:
    """What a RAG search is confined to (`turn.TOOL_PARAM_RESTRICT_TO`): the IMDb ids and the titles with year of the allowed items. Both are sent because
    an item may lack the id (a ranking from the cinema database carries `work_id` only) and the id alone would drop it."""
    return {"imdb_ids": [it.imdb_id for it in allowed.items if it.imdb_id],
            "titles": [{"title": it.title, "original_title": it.original_title, "year": it.year} for it in allowed.items]}


def exclude_payload(queue: list[ResultSet], kind: str) -> dict[str, Any]:
    """Every work of `kind` the user was already shown in this conversation (`turn.TOOL_PARAM_EXCLUDE`, same shape as `restrict_payload`): a NEW search of a RAG
    never returns them again. Empty when the queue has none of that kind."""
    items = [it for rs in queue if rs.kind == kind for it in rs.items]
    if not items:
        return {}
    return {"imdb_ids": sorted({it.imdb_id for it in items if it.imdb_id}),
            "titles": [{"title": it.title, "original_title": it.original_title, "year": it.year} for it in items]}


def shown_block(queue: list[ResultSet], kinds: set[str]) -> str:
    """Text for the final answer when a NEW search left out the works the user was already shown: those works (with the country and director the source gave),
    and what to do with them. Italian like the other rules of the final prompt. Empty without such works."""
    lines: list[str] = []
    for rs in queue:
        if rs.kind not in kinds:
            continue
        for it in rs.items:
            extra = ", ".join(v for v in (it.country, it.director and f"dir. {it.director}") if v)
            lines.append(f"- {it.title}" + (f" ({it.year})" if it.year else "") + (f" [{extra}]" if extra else ""))
    if not lines:
        return ""
    return ("Titoli già proposti all'utente nei turni precedenti (non sono risultati di questa ricerca, che li ha esclusi):\n" + "\n".join(lines)
            + "\nNon riproporli come novità. Se la richiesta chiede di TENERE o FILTRARE ciò che era già stato proposto (per esempio «lasciami solo i film», «tieni quelli non americani», «aggiungine uno»), "
              "riporta prima quelli che soddisfano ancora il vincolo, usando SOLO il paese e i dati indicati qui (un titolo il cui paese non rispetta il vincolo si toglie; se il paese manca dillo), "
              "poi i risultati nuovi di questa ricerca.")


# ---- seed_expansion: the list is where a new search STARTS ------------------------------------------------------------------------------
MAX_SEEDS = 8


def seed_items(scope: Scope, queue: list[ResultSet]) -> tuple[ResultItem, ...]:
    """The works a seed_expansion starts from: the picked items of the set, else its first `MAX_SEEDS`. Empty when the set is gone."""
    source = next((rs for rs in queue if rs.set_id == scope.set_id), None)
    if source is None:
        return ()
    chosen = [it for it in source.items if not scope.picks or it.n in scope.picks]
    return tuple(chosen[:MAX_SEEDS])


def seed_payload(seeds: tuple[ResultItem, ...]) -> list[dict[str, Any]]:
    """What a RAG search is told it starts from (`turn.TOOL_PARAM_SEEDS`): titles with year; the search cites them as references, so they also stay out of its results."""
    return [{"title": it.title, "original_title": it.original_title, "year": it.year} for it in seeds]


def seed_block(scope: Scope, seeds: tuple[ResultItem, ...]) -> str:
    """Text for the final answer under seed_expansion: the starting works are not new results."""
    if not seeds:
        return ""
    return ("Punto di partenza della ricerca: " + "; ".join(f"{it.n}. {it.title}" + (f" ({it.year})" if it.year else "") for it in seeds)
            + ". Sono titoli che l'utente ha già visto nell'elenco: non riproporli come risultati nuovi (salvo richiesta esplicita), e non dire che sono «simili a sé stessi».")


# ---- replace: one or more items of the list are swapped for others ------------------------------------------------------------------------
def replace_constraints(scope: Scope, queue: list[ResultSet]) -> dict[str, Any]:
    """The negative constraints a replacement carries into the new search (`exclude_works`, same payload as `exclude_payload`): the genres of the items
    being replaced (their own, as the source wrote them; the user asked for something different) and the countries the list's search already excluded.
    Empty when the list has none of either. Pure."""
    source = next((rs for rs in queue if rs.set_id == scope.set_id), None)
    if source is None or scope.mode != REPLACE:
        return {}
    genres: list[str] = []
    for it in source.items:
        if it.n in scope.picks:
            for g in (it.genres or "").split(";"):
                g = g.strip().lower()
                if g and g not in genres:
                    genres.append(g)
    countries = [str(c) for c in source.filters.get("avoid_countries") or [] if str(c).strip()]
    return {**({"avoid_genres": genres} if genres else {}), **({"avoid_countries": countries} if countries else {})}


def replace_k(scope: Scope) -> int:
    """How many titles a replacement asks the RAG for: one per replaced place plus a spare, used only if one of the first does not meet the request's constraints."""
    return len(scope.picks) + 1


def same_work(a: ResultItem, b: ResultItem) -> bool:
    """The same work: equal IMDb ids, or a shared normalised title (Italian or original) with years that agree (within one; a missing year does not contradict).
    The TMDb id alone is not enough (film and series ids overlap). Pure."""
    if a.imdb_id and b.imdb_id:
        return a.imdb_id == b.imdb_id
    names = lambda it: {n for n in (_norm(it.title), _norm(it.original_title or "")) if n}
    if not names(a) & names(b):
        return False
    return a.year is None or b.year is None or abs(a.year - b.year) <= 1


def merge_replaced(queue: list[ResultSet], new_sets: list[ResultSet], scope: dict[str, Any] | None) -> list[ResultSet]:
    """After a `replace` turn the list the user holds is the old one with the picked places swapped (pure). The new titles take the places in order; a title that
    is one of the removed ones, or one that is already in the list, is never taken (it is skipped before the places are filled, so the spare can fill in). A place
    with no valid new title stays VACANT: it is not refilled with the removed title, the other places keep their numbers. The removed works are recorded in
    `removed` (chained from the source list) for the output filter. The old list stays in the queue, so every title of it is still excluded from new searches.
    Without a replace scope or a source list, `new_sets` is returned unchanged; with a source list but no new list of the same kind (nothing found, tool failed)
    the merged list is the survivors alone."""
    if not scope or scope.get("mode") != REPLACE:
        return new_sets
    source = next((rs for rs in queue if rs.set_id == scope.get("set_id")), None)
    picks = sorted({int(p) for p in scope.get("picks") or []})
    if source is None or not picks:
        return new_sets
    fresh = next((rs for rs in new_sets if rs.kind == source.kind and rs.source_tool == source.source_tool), None)
    gone = [it for it in source.items if it.n in picks]
    kept = [it for it in source.items if it.n not in picks]
    usable = [it for it in (fresh.items if fresh else []) if not any(same_work(it, other) for other in [*gone, *source.removed, *kept])]
    swapped = {n: it.model_copy(update={"n": n}) for n, it in zip(picks, usable)}
    items = sorted([*kept, *swapped.values()], key=lambda it: it.n)
    merged = ResultSet(set_id=fresh.set_id if fresh else f"T{next_turn_index(queue)}.1", kind=source.kind, source_tool=source.source_tool, operation=source.operation,
                       filters={**source.filters, **(fresh.filters if fresh else {})}, items=items, removed=[*source.removed, *gone])
    return [merged if rs is fresh else rs for rs in new_sets] if fresh else [merged, *new_sets]


def without_removed(records: dict[str, dict[str, Any]], queue: list[ResultSet]) -> dict[str, dict[str, Any]]:
    """The output filter: the card records of a turn minus the works the user replaced out of a list (see `ResultSet.removed`). Cards come from tool results, so a
    removed title that a search or a poster lookup returned again can never reach `Risultati`. Pure; a record that is not a TMDb card is kept."""
    removed = [it for rs in queue for it in rs.removed]
    if not removed:
        return records
    def card(record: dict[str, Any]) -> ResultItem | None:
        title = record.get("title")
        return ResultItem(n=0, title=title, original_title=_text(record.get("original_title")), year=_year(record.get("release_date")), imdb_id=_text(record.get("imdb_id"))) if isinstance(title, str) and title.strip() else None
    return {k: v for k, v in records.items() if (c := card(v)) is None or not any(same_work(c, r) for r in removed)}


def replace_block(scope: Scope, queue: list[ResultSet], constraints: dict[str, Any]) -> str:
    """Text for the final answer under `replace`: which places are swapped, what the search left out, and that the other places stay."""
    source = next((rs for rs in queue if rs.set_id == scope.set_id), None)
    if source is None:
        return ""
    gone = [it for it in source.items if it.n in scope.picks]
    parts = ["Sostituzione richiesta: togli " + "; ".join(f"{it.n}. {it.title}" + (f" ({it.year})" if it.year else "") for it in gone)
             + " e metti al suo posto un titolo NUOVO dei risultati di questa ricerca; gli altri elementi dell'elenco restano com'erano, nello stesso ordine."]
    if constraints.get("avoid_genres"):
        parts.append("La ricerca ha escluso i generi: " + ", ".join(constraints["avoid_genres"]) + ".")
    if constraints.get("avoid_countries"):
        parts.append("La ricerca ha mantenuto l'esclusione dei paesi: " + ", ".join(constraints["avoid_countries"]) + ".")
    kept = [it for it in source.items if it.n not in scope.picks]
    parts.append("Elenco attivo che resta: " + ("; ".join(f"{it.n}. {it.title}" + (f" ({it.year})" if it.year else "") for it in kept) or "nessun altro titolo") + ". "
                 "I titoli tolti non vanno più nominati né come risultati né come «mantenuti»; il testo e le schede parlano dello stesso elenco.")
    parts.append(f"I risultati sono {len(scope.picks) + 1}: i primi {len(scope.picks)} coprono i posti, l'ultimo serve solo se uno dei primi non rispetta i vincoli della richiesta "
                 "(anno, genere, paese). Se un titolo che resta nell'elenco non rispetta i vincoli posti in questo turno, dillo e dì che esce dall'elenco attivo. "
                 "Se non c'è un titolo valido per ogni posto, dì chiaramente che quel posto resta vacante e che non c'è un sostituto conforme, lasciando intatti gli altri: non reintrodurre un titolo escluso e non proporne uno dello stesso genere.")
    return " ".join(parts)
