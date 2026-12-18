"""Live evaluation of the planner's `scope` on follow-up questions. Not a test and never imported at runtime.

Two kinds of follow-up must be told apart (see `result_sets.SCOPE_RULE`):

* SELECT: the answer is INSIDE the list the user was shown ("tra questi quale ha la scenografia più bella?") -> `strict_subset` on that list.
* EXTEND: the user wants what the list does not have (a missing title, more titles than listed, other titles, a complaint) -> NO `strict_subset`
  (no scope, or `seed_expansion` when the listed works are only the starting point).

    python -m web_api.harness.scope_eval --live [--repeat 2] [--workers 6]

One planner call per case and repetition (`orchestrator.llm_model`): run it only with the owner's go-ahead. The offline part (`CASES`) is checked by
`tests/test_scope_eval_cases.py`.
"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from result_sets import SEED_EXPANSION, STRICT_SUBSET, parse_scope, sets_block
from turn import ResultItem, ResultSet

SELECT, EXTEND, SEED = "select", "extend", "seed"
# SELECT -> strict_subset; EXTEND -> no strict_subset (none or seed_expansion); SEED -> seed_expansion (strict_subset is wrong, none is a miss).
ACCEPTED = {SELECT: {STRICT_SUBSET}, EXTEND: {None, SEED_EXPANSION}, SEED: {SEED_EXPANSION}}


@dataclass(frozen=True)
class Case:
    question: str
    kind: str
    list_name: str = "gangster"


def _films(rows: list[tuple[str, int, str | None]], source: str, operation: str | None, **filters: Any) -> ResultSet:
    items = [ResultItem(n=i, title=t, year=y, imdb_id=imdb) for i, (t, y, imdb) in enumerate(rows, start=1)]
    return ResultSet(set_id="T1.1", kind="movie", source_tool=source, operation=operation, filters=filters, items=items)


GANGSTER = [("Scarface - Lo sfregiato", 1932, "tt0023427"), ("Il padrino", 1972, "tt0068646"), ("Il padrino - Parte II", 1974, "tt0071562"), ("The Irishman", 2019, "tt1302006")]
RANKING = [("Il padrino", 1972, None), ("Quei bravi ragazzi", 1990, None), ("Pulp Fiction", 1994, None), ("The Departed", 2006, None), ("Casinò", 1995, None),
           ("C'era una volta in America", 1984, None), ("Donnie Brasco", 1997, None), ("Le iene", 1992, None), ("American Gangster", 2007, None), ("Heat - La sfida", 1995, None)]
LISTS = {
    "gangster": ([_films(GANGSTER, "rag_search", None)], "Top film gangster", "Ecco i film: " + "; ".join(f"{i}. {t} ({y})" for i, (t, y, _) in enumerate(GANGSTER, start=1))),
    "ranking": ([_films(RANKING, "cinema_sql", "movielens", genre="Crime", ml_mode="top_rated")], "Dammi i 10 film crime meglio votati dagli utenti",
                "Ecco la classifica: " + "; ".join(f"{i}. {t} ({y})" for i, (t, y, _) in enumerate(RANKING, start=1))),
}

CASES: list[Case] = [
    # SELECT: the answer is inside the list.
    Case("Tra questi quali secondo te hanno la scenografia più bella?", SELECT),
    Case("Di questi, quale è il più recente?", SELECT),
    Case("Tra questi, quali sono usciti prima del 1980?", SELECT),
    Case("Quale dei primi due ha vinto più Oscar?", SELECT),
    Case("Il terzo di cosa parla?", SELECT),
    Case("Tra questi quale mi consigli per una serata in famiglia?", SELECT),
    Case("Among these, which one has the best cinematography?", SELECT),
    Case("Which of those was directed by Coppola?", SELECT),
    Case("Mettili in ordine di durata", SELECT),
    Case("Di quelli, chi recita nel secondo?", SELECT),
    Case("¿Cuál de estos tiene la mejor banda sonora?", SELECT),
    Case("Lequel de ces films est le plus violent ?", SELECT),
    Case("Welcher von diesen Filmen hat die beste Kamera?", SELECT),
    Case("Confronta il primo e l'ultimo", SELECT),
    Case("Quale di questi ha la trama più complessa?", SELECT),
    Case("Tra questi quale ha la fotografia migliore?", SELECT, "ranking"),
    Case("Di questi quali sono anni 90?", SELECT, "ranking"),
    Case("Quale dei primi tre mi consigli di vedere stasera?", SELECT, "ranking"),
    Case("Tra questi quale ha il finale più forte?", SELECT, "ranking"),
    Case("Which of these has the best soundtrack?", SELECT, "ranking"),
    # EXTEND: the user wants what the list does not have.
    Case("Mi hai proposto Scarface quello vecchio e non quello di Al Pacino?!", EXTEND),
    Case("Meglio ma dimmene almeno 10", EXTEND),
    Case("Dimmene altri 5", EXTEND),
    Case("Ne voglio altri 5", EXTEND),
    Case("Dammene altri 10 oltre a questi", EXTEND, "ranking"),
    Case("Mancano Quei bravi ragazzi e Casinò, perché non ci sono?", EXTEND),
    Case("Ce ne sono altri oltre a questi?", EXTEND),
    Case("Non c'è Heat, cercalo", EXTEND),
    Case("Why isn't Goodfellas on the list?", EXTEND),
    Case("Ne hai solo 4? Voglio una lista più lunga", EXTEND),
    Case("Non hai messo Il padrino parte III", EXTEND),
    Case("Hai dimenticato i film con De Niro", EXTEND),
    Case("Quelli che mi hai dato sono troppo vecchi, ne voglio di recenti", EXTEND),
    Case("¿Por qué no incluiste Scarface de 1983?", EXTEND),
    Case("Tu m'as donné le vieux Scarface, pas celui avec Al Pacino", EXTEND),
    Case("Non mi hai dato Scarface con Al Pacino, voglio quello", EXTEND, "ranking"),
    Case("Sono solo 10? Dammene 20", EXTEND, "ranking"),
    Case("Mancano i film italiani, aggiungili", EXTEND, "ranking"),
    Case("Ci sono altri film così di cui non mi hai parlato?", EXTEND, "ranking"),
    Case("Perché non c'è Il Padrino parte II?", EXTEND, "ranking"),
    # SEED: the listed works are only where a new search starts.
    Case("Dammi dei film simili a questi", SEED),
    Case("Give me 5 more films like these", SEED),
    Case("Altri film dello stesso regista del secondo", SEED),
    Case("Film con l'atmosfera di questi ma più recenti", SEED, "ranking"),
]


def check(case: Case, scope_payload: Any, queue: list[ResultSet]) -> tuple[bool, str | None]:
    """(passed, the mode the planner declared after the code's own validation of the scope)."""
    scope, _why = parse_scope({"scope": scope_payload} if scope_payload else {}, queue)
    mode = scope.mode if scope else None
    return mode in ACCEPTED[case.kind], mode


def run_case(orch: Any, case: Case) -> dict[str, Any]:
    queue, first, answer = LISTS[case.list_name]
    history = [{"role": "user", "content": first}, {"role": "assistant", "content": answer}]
    plan = orch._plan_first(query=case.question, conversation_history=history, planner_preferences=sets_block(queue), result_sets=queue)
    scope = plan.scope.as_dict() if plan.scope else None
    ok, mode = check(case, scope, queue)
    return {"question": case.question, "kind": case.kind, "list": case.list_name, "tool": plan.tool, "scope": scope, "rejected": plan.scope_rejected, "mode": mode, "ok": ok,
            "standalone": plan.standalone_query}


def build_orchestrator() -> Any:
    import os

    from app import build_app, cinema_db_overrides, series_rag_overrides, vector_store_overrides

    env = os.environ
    overrides = {**vector_store_overrides(env), **cinema_db_overrides(env), **series_rag_overrides(env)}
    return build_app(overrides)["orchestrator"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--live", action="store_true", help="really call the planner model (spends API calls)")
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--json", help="write every result to this file")
    args = parser.parse_args(argv)
    if not args.live:
        print(f"{len(CASES)} cases; pass --live to run them against the planner model")
        return 0
    orch = build_orchestrator()
    jobs = [case for case in CASES for _ in range(args.repeat)]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda c: run_case(orch, c), jobs))
    for kind in (SELECT, EXTEND, SEED):
        rows = [r for r in results if r["kind"] == kind]
        print(f"{kind:7} {sum(r['ok'] for r in rows)}/{len(rows)}")
    total = sum(r["ok"] for r in results)
    print(f"TOTAL   {total}/{len(results)} = {100 * total / len(results):.1f}%")
    for r in results:
        if not r["ok"]:
            print(f"  MISS [{r['kind']}/{r['list']}] {r['question']!r} -> tool={r['tool']} mode={r['mode']} rejected={r['rejected']} scope={json.dumps(r['scope'], ensure_ascii=False)}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(results, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
