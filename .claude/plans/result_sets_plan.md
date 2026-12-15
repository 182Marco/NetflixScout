# Piano: riferimenti ai risultati precedenti («tra questi», «come questi», «il terzo») gestiti dal codice

## Context
Turno 1 («10 film di lingua originale tedesca più premiati») → `cinema_sql.awards_ranking`, risposta corretta.
Turno 2 («Tra questi, quelli fatti meglio per i luoghi») → film italiani/ungheresi fuori dall'insieme e dal filtro di lingua.
Il tool del turno 2 è dedotto (nei log non c'è traccia): i tre film vengono da una ricerca per trama, quindi `rag_search`.

## Causa
L'insieme «questi» esiste solo come testo nella risposta dell'assistente (history = `{role, content}`, `web_api/conversations/store.py`).
- Id (`imdb_id`, `work_id`) e filtri del turno 1 (`original_language=de`) sono persi.
- `_plan_first` (`orchestrator.py:715`) fa in una sola chiamata riscrittura e scelta del tool; nessuna regola dice che «tra questi» = elenco precedente; il planner sceglie il RAG per «luoghi».
- `rag_search` non può limitarsi a un insieme: i filtri positivi sono anno, paese, regista, attore, parole rare (`tool/rag/film/retrieval/index.py:84-92`); i titoli citati sono solo `like_titles`/`avoid_titles`.
- Nessuna guardia a valle: né `SettingsPolicy.check_step` (`preferences/policy.py:99`) né la risposta finale verificano l'appartenenza all'insieme.
- Secondo difetto: «fatti meglio» è un giudizio critico che nessun dato contiene; il bot l'ha detto, ma ha comunque proposto film fuori insieme.

## 1. Coda di insiemi tipizzati (al posto di un solo `last_result_set`)
- Nuovo dato neutro in `turn.py` (nessun import da canali/tool): `ResultSet{set_id, kind: movie|series|person, source_tool, operation, filters, items[]}`,
  `items[] = {n, title, year, imdb_id?, tmdb_id?, work_id?, person_id?, original_language?, director?, country?}`: i metadati sono già estratti, il planner non li ricostruisce dal testo.
- Estrattori puri, uno per sorgente, in un modulo `result_sets.py` accanto a `turn.py`; riusano la lettura già esistente in `web_lists/hydrate/index_steps.py` (`tmdb_calls.data.items`, `youtube…`) e aggiungono `cinema_sql` (righe delle operazioni di elenco: `awards_ranking`, `filmography`, `ratings`, `movielens`, `cast`), `metadata.films` del RAG film e `metadata.series_rag.items`.
  Un turno può produrre più insiemi (uno per tipo); una persona citata (regista, attore) è un insieme `person`.
- Coda limitata (ultimi 4 insiemi, FIFO), tenuta **fuori dalla history**: `Conversation.result_sets` nel web, variabile del loop nel terminale (come `last_blocked`). Un turno senza elenchi non cancella la coda.
- Solo gli insiemi **mostrati all'utente** entrano in coda (item presenti nella risposta o nelle schede), non l'intero pool dei tool.
- Al planner arriva un blocco compatto, numerato per insieme (`S1`, `S2`…), con titoli, anno, filtri applicati; ids nel blocco ma mai nel testo della risposta (regola già in vigore).
  Senza insiemi il prompt è identico a prima (test con hash, come `NO_FLAG_PLANNING_SHA256`).

## 2. Due scope, dichiarati dal planner e applicati dal codice
Il planner aggiunge a `_plan_first` un campo `scope: {mode, set_id, picks?}` (stessa chiamata, nessuna chiamata in più). Validazione in codice: `set_id` esistente, `picks` ⊂ item dell'insieme, altrimenti scope scartato e nota.
- **`strict_subset`** («tra questi», «di questi», «il terzo», «quelli usciti dopo il 2000»): l'ambito è l'insieme.
  - Guardia in `check_step`: i tool di scoperta sono **vietati** (`rag_search`, `series_rag_search`, `tmdb_search` discover/search/trending/recommendations, `cinema_sql` senza id, `wikidata_search resolve`). Fallback `blocked_by_scope`, riprova del planner al massimo 2 volte (schema di `blocked_by_setting`), poi `partly_blocked_by_scope`.
  - Ammessi i tool per entità, con id **iniettati dal codice** dall'insieme e argomenti fuori insieme rimossi (come la guardia di `content_type`): `wikipedia_search`, `tmdb_search` per id, `omdb_search titles`, `cinema_sql` per `imdb_id`/`work_id`, e il RAG con `restrict_ids` (punto 3).
  - Filtri semplici sui metadati già estratti (anno, paese, lingua originale, regista) si applicano in codice sull'insieme, senza tool.
  - Risposta finale: riceve «Insieme ammesso» e la regola «non presentare film fuori insieme»; `web_lists/select/select_refs.py` accetta solo id dell'insieme; se l'insieme non basta a rispondere lo si dice (es. giudizi critici su luoghi), senza proporre altri film.
- **`seed_expansion`** («film come questi», «altri del regista del secondo», «cosa ha fatto l'attore del primo»): gli id dell'insieme sono **il punto di partenza**, il risultato può uscirne.
  - Nessun blocco dei tool di scoperta; il codice inietta i semi: per il RAG `like_titles` risolti per `imdb_id`, per TMDb `similar`/`recommendations` con id, per `cinema_sql` `person_id`/`work_id` del seme.
  - I semi sono esclusi dall'output (non si consiglia ciò che l'utente già vede) salvo richiesta contraria; la guardia verifica che gli id passati siano dell'insieme (mai scritti a memoria).
  - Gli insiemi `person` servono qui: «un altro film del regista di questi» parte dalle persone dell'insieme.
- Ambiguità fra i due: il planner sceglie `strict_subset` solo con marcatori di perimetro («tra», «di questi», numero d'ordine); in dubbio con più insiemi plausibili il chiarimento esistente (`needs_clarification`).
- Terminale e web uguali (`tests/test_presenter_parity.py`): la storia racconta «Cerco tra i 10 film dell'elenco precedente» / «Parto da questi film».

## 3. `restrict_ids` nel RAG, subito (non fase 2)
- `FilmIndexToolInput` e `SeriesRagToolInput` ricevono `restrict_ids: list[str]`, **non** nello schema del planner (`planner_schema` lo esclude, come `turn_id`): lo imposta solo il codice dall'insieme.
- Film: `FieldCondition(key="imdb_id", match=MatchAny(any=ids))` in `must` (`tool/rag/film/retrieval/index.py`, accanto agli altri filtri). Serie: stesso campo, già con indice KW in `pipelines/wikipedia_series/index.py:39`.
  Il payload film contiene `imdb_id` (verificato in `indexing/v3.py:199`) ma non risulta un indice di payload: su 41k punti `MatchAny` funziona anche senza, ma conviene un indice KW. **Non si scrive mai sulla collezione dall'applicazione**: se si vuole l'indice, è un'operazione offline da autorizzare. Il piano parte senza.
- Con `restrict_ids` il pool e le esclusioni agiscono dentro l'insieme; il riordino LLM lavora su ≤10 candidati. Item senza `imdb_id` (0,8% nei film): restano nel risultato per titolo normalizzato (`title_norm`/`original_title_norm`, filtro già esistente a `index.py:69`) invece di sparire.
- Nota `restricted_to_set` nei `search_notes`, e se il filtro svuota il risultato lo si dichiara (`empty` con motivo), mai un ripiego sul catalogo intero.
- Il parser dei segnali riceve la richiesta già ridotta alla parte semantica («luoghi, ambientazione»): con l'insieme non va più riscritta la lingua.

## File critici
`turn.py` (`ResultSet`), nuovo `result_sets.py` (estrattori), `orchestrator.py` (`_plan_first`/`_plan_next`: blocco insiemi, campo `scope`, guardia), `app.py` (`handle_query`, regola nuova in `CONFIG["orchestrator"]["instructions"]`), `preferences/policy.py` (`check_step` per `blocked_by_scope`), `web_api/conversations/store.py` + `streaming/runner.py` (coda per conversazione), `tool/rag/film/{models.py,retrieval/index.py,retrieval/adapter.py}`, `tool/rag/series/{models.py,retrieval/index.py}`, `web_lists/select/select_refs.py`, `presenters/story_view.py`.

## Verifica (tutta offline)
1. Estrattori: righe `awards_ranking`, `metadata.films`, `series_rag.items`, `tmdb_calls` → `ResultSet` con i metadati; coda FIFO a 4; i turni senza elenchi non la svuotano.
2. `strict_subset` con planner finto che sceglie `rag_search` senza `restrict_ids` → il codice li inietta; con `discover_movies` → bloccato, `blocked_by_scope`, secondo tentativo compatibile.
3. `seed_expansion`: i semi arrivano ai tool come id, non come testo; i semi sono esclusi dall'output; `set_id` inventato → scope scartato.
4. RAG: `restrict_ids` produce il filtro Qdrant atteso (client finto) e, con Qdrant reale acceso, 22 controlli di `run_rag_infra_check` invariati più un caso con 10 id (gratis, vettori memorizzati).
5. Senza insiemi i prompt sono byte-identici (hash); parità terminale/web; `tests/test_tool_package.py` (nessun import fra domini).
6. Caso di regressione in `routing_cases.py` con la history reale di questa sessione. La valutazione live del planner (crediti) solo con la tua autorizzazione.

## Rifiniture aggiunte (strict_subset)
**R1. Filtro locale prima dei tool.** Se i metadati già in `ResultSet.items` (year, original_language, country, director…) bastano a un filtro semplice
(«usciti dopo il 2000», «quelli tedeschi»), il codice lo applica sull'insieme e nessun tool parte. Il planner dichiara il filtro in forma
strutturata (`scope.filter = {field, op, value}`, campi in allowlist); il codice lo valuta. I tool perimetrati con id partono solo per dati
assenti dai metadati (ambientazione, luoghi, trama, schede esterne).
**R2. Vuoto motivato, mai promozione.** Nessuna corrispondenza dentro l'insieme, oppure domanda che richiede un giudizio critico o un dato
non presente («fatti meglio per i luoghi»): risultato vuoto con motivo (`empty`, `no_match_in_set` / `data_not_available`) e la risposta dichiara
il limite dei dati. Mai presentare elementi dell'insieme come corrispondenze valide, mai proporre film fuori insieme.

## Step e tracker
File di avanzamento: `.claude/plans/result_sets_plan.md` (la cartella `claude/` non esiste; la convenzione del repo è `.claude/plans/`).
Prima azione dopo l'approvazione: scrivere lì questo piano completo; a fine di ogni step aggiornare stato, punto esatto raggiunto e variazioni.
1. `ResultSet` in `turn.py` + estrattori `result_sets.py` + test.
2. Coda per conversazione (web `Conversation.result_sets`, terminale) + blocco `S1…` nel prompt del planner + test hash «senza insiemi = identico».
3. Campo `scope` (validazione) + regola di routing in `CONFIG`.
4. Guardia `strict_subset` in `check_step` (`blocked_by_scope`) + filtro locale R1 + esito vuoto R2.
5. `restrict_ids` in RAG film e serie.
6. `seed_expansion` (semi come id, esclusione dei semi).
7. Risposta finale/`web_lists`, storia terminale/web, parità, caso di regressione in `routing_cases.py`, documentazione (`AGENTS.md`, `mappa.html`).

---
# TRACKER (aggiornato a fine di ogni step)
| Step | Stato | Note |
|---|---|---|
| 1 ResultSet + estrattori + test | FATTO | `turn.py` (`ResultItem`, `ResultSet`), `result_sets.py` (`extract_result_sets`, `push_sets`), `tests/test_result_sets.py` (4 test verdi) |
| 2 Coda per conversazione + blocco nel prompt | FATTO | `handle_query(result_sets=)` → `TurnResult.result_sets`; web `Conversation.result_sets` (committata solo con `finish_turn`), terminale nel loop; `result_sets.sets_block` aggiunto a `planner_preferences` in `LLMOrchestrator.run`; test in `test_result_sets.py`, `test_preferences_orchestrator.py`, `test_web_api_endpoints.py` |
| 3 Campo `scope` + regola di routing | FATTO | `result_sets.py`: `Scope`, `ScopeFilter`, `parse_scope`, `SCOPE_RULE`; `orchestrator._Plan.scope/scope_rejected`, `_plan_first(result_sets=)`, `decision["scope"]` / `decision["scope_rejected"]`; 356 test verdi nei file toccati |
| 4 Guardia strict_subset + filtro locale R1 + vuoto R2 | FATTO | `result_sets.py`: `scope_items` (picks + filtro locale), `check_scope_step`, `scope_block`; `orchestrator.run`: guardia `blocked_by_scope`, risposta senza tool, `scope_text` nel prompt finale; testi storia it/en/de; suite offline completa verde tranne 1 test già rotto prima (`test_rebuild_docs`, scarica tiktoken, rete bloccata) |
| 5 `restrict_ids` RAG film e serie | FATTO | parametro `restrict_to` (`turn.TOOL_PARAM_RESTRICT_TO`), non `restrict_ids`; film: `index.restriction_filter`/`in_restriction`, `search(restrict=)`, `run_film_index(restrict=)`; serie: `search(restrict=)` con controllo a valle; guardia: RAG ammessi solo su liste del proprio tipo; verificato su Qdrant reale (4/4, sola lettura); suite offline 3421 passati |
| 6 seed_expansion | FATTO | `turn.TOOL_PARAM_SEEDS` (`seed_titles`), `result_sets.seed_items/seed_payload/seed_block` (max 8 semi), RAG film (`run_film_index(seeds=)` → `like_titles`) e serie (`like_titles`): i semi sono citati come riferimenti, quindi esclusi dai risultati e orientano la ricerca; iniezione solo se la lista è del tipo del RAG; suite offline 3426 passati |
| 7 Risposta finale, web_lists, storia, parità, regressione, docs | FATTO | storia it/en/de per scope (`scope_strict`/`scope_seed` nello step `planning`), scenario completo offline in `tests/test_result_sets.py`, `AGENTS.md` e `mappa.html` aggiornati; suite offline 3427 passati |

Punto esatto raggiunto: TUTTI GLI STEP CHIUSI (1–7). Resta da fare, fuori piano e da autorizzare: valutazione LIVE del planner (a pagamento) sulla dichiarazione di `scope`; nessun commit eseguito.
Variazioni dal piano: (a) il file tracker sta in `.claude/plans/` e non in `claude/` (non esiste); (b) gli item di `awards_ranking` non portano imdb_id né original_language (il database non li restituisce in quella riga): il filtro di lingua resta in `ResultSet.filters`, gli id si risolvono per `work_id`; (c) estrattori su `{tool, arguments, result}` dei passi, non sui TraceStep (i metadati dei tool stanno nel result).(d) il blocco per il planner è accodato a `planner_preferences` (stessa via delle preferenze), quindi arriva a tutte le chiamate del planner e non alla risposta finale; (e) la coda contiene gli elenchi restituiti dai tool nel turno, non quelli verificati come presenti nel testo della risposta (approssimazione; si restringe nello step 7 con `web_lists`); (f) `tests/web_api_support.py:FakeOrchestrator.run` accetta `result_sets`; (g) `tests/web_api/test_web_api_archive 2.py` è una copia di conflitto iCloud: lo escludo dalle esecuzioni (`--ignore`); `test_web_api_archive.py` passa (11/11, anche prima delle modifiche).
(h) la regola di routing dello scope NON sta in `CONFIG["orchestrator"]["instructions"]` ma in `result_sets.SCOPE_RULE`, accodata al blocco degli insiemi: senza insiemi il prompt resta byte-identico (hash `NO_FLAG_PLANNING_SHA256` verde) e nessuna valutazione di routing esistente cambia; (i) scope rifiutato = scartato con motivo (`no_sets`, `unknown_mode`, `unknown_set`, `invalid_picks`), un filtro non valido è scartato da solo; (j) la guardia dello step 4 NON passa da `SettingsPolicy` (che esiste solo nel web): il terminale non ha preferenze, quindi la guardia di scope vive nel ciclo di `run` e vale per entrambi i canali.
(k) step 4: nessun «risultato sintetico» come chiamata finta: il blocco `scope_text` (elementi ammessi, esito del filtro, regola sul dato mancante) entra nel prompt finale; senza tool la decisione ha `tool: None`; (l) con filtro locale, un passo bloccato chiude il turno senza richiamare il planner; senza filtro il planner riprova (max 2) ma un passo identico fa terminare per `repeated_step`; (m) filtro `original_language` soddisfatto dai filtri del set stesso (awards_ranking con original_language=de); campo assente = «non verificabile» (contato in `unknown`), mai corrispondenza; (n) nessuna riscrittura degli argomenti fuori insieme (decisione: blocco intero del passo, più prudente della rimozione parziale); (o) i RAG restano bloccati sotto strict_subset finché non esiste `restrict_ids` (step 5).
(p) step 5: il nome è `restrict_to` (dict `{imdb_ids, titles[{title, original_title, year}]}`) e non `restrict_ids`, perché le righe di `awards_ranking` hanno solo `work_id` e senza titoli sarebbero sparite; (q) NON è un campo di `FilmIndexToolInput`/`SeriesRagToolInput`: lo imposta solo l'orchestratore e il valore scritto dal planner è scartato (test); (r) film: filtro Qdrant `imdb_id` OR `title_norm` OR `original_title_norm`, poi controllo esatto con anno ±1 (un omonimo di un altro anno non passa); serie: filtro nel passo denso + controllo a valle su tutti i percorsi (titolo esatto, elenchi); (s) nessun indice di payload nuovo sulla collezione film (`imdb_id` non indicizzato): il filtro funziona comunque (provato sulla collezione reale); (t) lista vuota di vincoli = nulla può corrispondere (filtro su `__none__`), mai il catalogo intero; (u) `restricted_to_set` e `no_match_in_the_restriction` nelle note del RAG; nel codice dei tool il parametro è passato solo se presente (i test con fake a firma fissa restano validi).
(v) step 6: NON ho implementato la validazione «gli id passati sono dell'insieme» sotto seed_expansion: un id può legittimamente venire da un passo precedente dello stesso turno (la regola esiste già nel prompt), quindi la guardia darebbe falsi blocchi; l'unico vincolo in codice è l'iniezione dei semi; (w) l'esclusione dei semi dall'output è in codice solo per i due RAG (i semi sono `like_titles`, già esclusi dalla ricerca); per `tmdb_search`/`cinema_sql` è una regola nel prompt finale (`seed_block`), non verificata in codice: limite noto; (x) con seed_expansion `scope_text` porta solo i semi, nessun `allowed` e nessuna guardia dei tool di scoperta.
(y) step 7: `web_lists/select/select_refs.py` NON modificato: le schede web nascono dai risultati dei tool del turno, e sotto strict_subset i tool possono nominare/cercare solo opere dell'elenco (guardia + `restrict_to`), quindi il vincolo di appartenenza sarebbe ridondante; (z) la storia dello scope viaggia nello step `planning` (emesso anche con un solo tool quando c'è uno scope); (aa) `tests/test_tmdb_original_language.py::test_shared_limit_holds_across_threads` è instabile (soglia temporale di un limiter di thread, file non toccato; passa e fallisce a raffiche con lo stesso codice) e `tests/test_rebuild_docs.py::test_the_paid_steps_are_guarded_and_the_runbook_says_so` fallisce senza rete (tiktoken): entrambi preesistenti.
