"""Live check of the domain classifier (gpt-4o-mini, costs a few cents): the anime cases that used to be blocked, the non-film controls, and every question of the routing
cases (all of them are film/series questions and must stay cinematic).   python -m movie_db.harness.evaluation.run_classifier_eval --live"""
from __future__ import annotations

import sys

ANIME_AND_CONTROLS = (
    ("Consigliami un anime", True), ("Consigliami un anime di avventura", True),
    ("Cerco un anime di avventura con un ragazzo che vuole diventare il più forte spadaccino", True),
    ("Quali sono i migliori anime sui samurai?", True), ("Anime mecha con una guerra tra colonie spaziali", True),
    ("What is a good anime about time travel?", True), ("Consigliami un anime di Studio Ghibli", True),
    ("Dimmi gli episodi della seconda stagione di Attack on Titan", True), ("Consigliami una serie animata per adulti", True),
    ("Il manga di Dragon Ball è stato adattato in anime: quando è uscito l'anime?", True),
    ("Consigliami una serie TV di fantascienza", True), ("Consigliami un film horror", True), ("Chi ha diretto Parasite?", True),
    ("Consigliami un manga", False), ("Consigliami un manga di avventura con samurai", False), ("Consigliami un videogioco di ruolo", False),
    ("Consigliami un fumetto Marvel da leggere", False), ("Consigliami un libro di fantascienza", False), ("Come si fa la carbonara?", False),
    ("Chi ha vinto lo scudetto nel 2005?", False), ("Spiegami la teoria della relatività", False),
    # Added with the block-only-off-topic rule: awards and facts about films must pass, and off-topic
    # subjects NOT in the prompt must be blocked (the prompt lists examples only, never a whitelist).
    ("Quali film hanno vinto l'Oscar nel 1998?", True), ("Chi ha vinto il Golden Globe come miglior film nel 2010?", True),
    ("Quanti incassi ha fatto Dune nel mondo?", True), ("Qual è il film con più premi Oscar di sempre?", True),
    ("Come si accorda un clavicembalo?", False), ("Quanto dura un giorno su Venere?", False),
    ("Qual è la formula molecolare del glucosio?", False), ("Come si coltiva il basilico in vaso?", False),
)


def main() -> int:
    if "--live" not in sys.argv:
        print(__doc__); return 2
    from dotenv import load_dotenv
    load_dotenv()
    from movie_db.harness.evaluation.routing_cases import ROUTING_CASES, SERIES_ROUTING_CASES
    from query_classifier.query_classifier import classify_query_domain
    bad = [(q, w) for q, w in ANIME_AND_CONTROLS if classify_query_domain(q, [])["is_cinema"] is not w]
    print(f"anime and controls: {len(ANIME_AND_CONTROLS) - len(bad)}/{len(ANIME_AND_CONTROLS)}", *bad, sep="\n  ")
    cases = [*ROUTING_CASES, *SERIES_ROUTING_CASES]
    blocked = [c.question for c in cases if not classify_query_domain(c.question, list(c.history)[-6:])["is_cinema"]]
    # Conversation controls (history of 3 turns): a complaint about the previous answer is never a block.
    follow_up = [{"role": "user", "content": "Consigliami 3 film di fantascienza con un finale aperto"},
                 {"role": "assistant", "content": "Solaris (1972), Stalker (1979), Primer (2004)"}]
    if not classify_query_domain("Perché non rispetti le condizioni che ti avevo dato?", follow_up)["is_cinema"]:
        blocked.append("[follow-up] Perché non rispetti le condizioni che ti avevo dato?")
    print(f"routing questions kept cinematic: {len(cases) - len(blocked)}/{len(cases)}", *blocked, sep="\n  ")
    return 0 if not bad and not blocked else 1


if __name__ == "__main__":
    sys.exit(main())
