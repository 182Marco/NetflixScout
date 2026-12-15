# Locandine mancanti: piano di fix e tracciamento

Stato: Fasi 1–4 implementate e verificate offline; V.3 live eseguita (12 domande); 1.4 fatto; niente commit; browser non provato. Regole: una fase alla volta; dopo ogni modifica o test spuntare la voce e aggiungere una riga di log (file toccati, esito test offline, edge-case). Nessuna chiamata live a pagamento (niente LLM/Qdrant live): solo test offline e la suite di `AGENTS.md` sez. 4.

## Diagnosi (riassunto)
Una scheda esce solo se passano tutte le porte: tool → enricher TMDb → `tmdb_calls.data.items` → risposta finale strict JSON (`lists`) → `web_lists.attach_lists` (`index_steps` → `select_refs` → `hydrate`) → evento SSE `lists` → frontend (`prepareItems` → `mergeMovies` → `Card`).
1. L'indice nasce solo da `tmdb_calls.data.items` (`web_lists/hydrate/index_steps.py`); gli item li producono solo `tmdb_search` e `TmdbRagEnricher` (registrato solo per `rag_search`/`series_rag_search`, `app.py:750-757`). Con `cinema_sql`, `omdb_search`, `wikidata_search`, `tvmaze_search`, `wikipedia_search` nessuna scheda (`if not index: return []`).
2. Enricher silenzioso: budget TMDb condiviso (`call_limit_reached`), `no_imdb_id`, `not_found`, eccezioni solo come `metadata.enrichment_error` (`orchestrator._enrich`).
3. Il modello decide se compilare `lists`; JSON invalido/omissioni → `lists: []` senza traccia; `attach_lists` ingoia ogni eccezione.
4. `select_refs`: quote esatta, `CUES` su tutto il prefisso, anno per omonimi, titolo ≠ forme note → falsi negativi.
5. Film citati fuori dai risultati dei tool non possono avere scheda.
6. Frontend senza difetti nel percorso; da verificare solo segnaposto per `poster_path` nullo.

## Fase 1 – Tutte le fonti alimentano l'indice
- [x] 1.1 Generalizzare `select_candidates` in `tool/tmdb/enrich.py` per leggere gli id (`imdb_id`/`tmdb_id`) dalle strutture di `cinema_sql`, `omdb_search`, `wikidata_search`, `tvmaze_search`
  - log: `tool/tmdb/enrich.py`: nuova `metadata_candidates` (walker su `metadata`: dict con `imdb_id` tt… + `title`/`name`, anno da year/release_year/premiered, dedup per id); flag `from_metadata` sull'enricher, usato solo se non ci sono chunks/enrich_candidates (RAG invariati)
- [x] 1.2 Registrare l'enricher per questi tool in `app.py` (`build_app`), senza cambiare i prompt dei tool
  - log: `app.py`: stesso tipo di enricher registrato per cinema_sql, omdb_search, wikidata_search, tvmaze_search (solo con mode imdb); config `metadata_max_candidates` 15, `poster_calls` 20. Aggiornati 4 test che fissavano «solo rag_search» (test_omdb_app, test_tmdb_app, test_wikipedia_app, test_youtube_app)
- [x] 1.3 Budget dedicato alle locandine, separato da `tmdb_search` (`poster_budget`, ~20/turno) in `tool/tmdb/enrich.py` / config
  - log: `tool/tmdb/tool.py`: `new_context(budget=)`; `enrich.py`: `poster_calls` crea un `CallBudget` proprio per enrichment, il budget del turno di `tmdb_search` non si tocca
- [x] 1.4 `awards_ranking` senza `imdb_id`: aggiungere l'id via `v_external_id` nella query oppure dichiarare il limite
  - log: `tool/cinema_db/operations.py:awards_ranking` chiama `_with_ids` a blocchi di 15 (stessa SQL del ranking, una query in più per blocco): ogni opera in classifica ha `imdb_id`; test su dati reali in `tests/test_cinema_awards_ranking.py`; live: 5/5 schede con locandina sul caso «5 film tedeschi con più premi»
- [x] 1.5 Test offline: risposta `cinema_sql` con film → item nello step `tmdb_calls`; budget TMDb esaurito da `tmdb_search` non blocca le locandine
  - log: `tests/test_tmdb_enrich_imdb.py`: +4 test (walker, cinema_sql → /find per id + card, senza flag nulla cambia, budget poster separato con budget turno esaurito)
- [x] 1.6 Esecuzione test offline Fase 1
  - log: `pytest tests` (non integration): 3439 passed, 6 skipped, 1 failed preesistente (`test_rebuild_docs::test_the_paid_steps_are_guarded…`, fallisce anche senza le mie modifiche, verificato con git stash)

## Fase 2 – Selezione deterministica dalla risposta
Note tecniche obbligatorie:
- (a) **Falsi positivi su titoli corti/comuni** («Her», «It», «Noi», «Lei»): match solo a confine di parola (come `_find`), solo contro i **candidati del turno** (record dell'indice), mai contro titoli esterni; per titoli di una sola parola breve o parola comune richiedere un segnale di formattazione (grassetto/corsivo/virgolette/maiuscola a inizio voce di elenco) oppure l'anno vicino, o l'ancoraggio alla quote del modello; documentare la soglia.
- (b) **`_name_forms` deve includere sempre i titoli localizzati in italiano** oltre a `title` e `original_title`: portare nell'indice i titoli it (alias dell'indice film, titolo it di TMDb/cinema_sql) e usarli in `_name_forms`.
- [x] 2.1 Nuovo scanner in `web_lists/select/`: ordine di apparizione nella risposta, max 12 per lista
  - log: nuovi `web_lists/select/scan_answer.py` (`scan_answer`, max 12, ordine del testo, solo record dell'indice, solo source tmdb) e `select/mentions.py` (fold a lunghezza costante, `mentions`, `negated`, `presenting_mention`)
- [x] 2.2 Negazione su finestra corta (≤4 parole prima del titolo) invece dell'intero prefisso della quote
  - log: `mentions.negated`: i cue contano solo nella stessa proposizione (stop a , ; : . ! ? parentesi, a capo, trattini) e entro 6 parole: «Se non l'hai visto, Parasite» passa, «Non ti consiglio X» e «Unlike X» no. `select_refs` ora usa la stessa logica (video con id invariati)
- [x] 2.3 Anno richiesto solo per omonimia reale tra film citati nella stessa risposta
  - log: l'anno serve solo se un altro record dell'indice ha lo stesso titolo, e deve seguire il nome (`Dune (2021)`); per i ref del modello la quote resta obbligatoria
- [x] 2.4 Implementare nota (a): anti falsi positivi per titoli corti/comuni
  - log: `mentions.is_plain_word`/`has_signal`: titolo di una parola ≤3 lettere o in `COMMON_TITLES` (her, it, noi, lei, io, tu…) conta solo con grassetto/virgolette attorno, anno subito dopo, o testa di voce di elenco; match a parole intere e solo contro l'indice del turno. Test `test_ordinary_word_titles_need_a_signal_in_the_text`. Limite: 4 lettere comuni non in lista passano senza segnale
- [x] 2.5 Implementare nota (b): titoli italiani sempre in `_name_forms` (index_steps + tmdb_item aliases)
  - log: `name_forms` = title + original_title + aliases (titoli italiani dell'indice film, già portati dall'enricher), anche senza articolo. Test `test_the_italian_title_of_the_index_finds_the_card`. Nota: per cinema_sql l'alias è il titolo del DB (non sempre italiano)
- [x] 2.6 Lista di ripiego `mixed` («Citati nella risposta») per i film trovati dal codice e assenti dalle liste del modello; con `lists: []` o JSON invalido le schede escono comunque
  - log: `attach_lists`: refs malformati o assenti non azzerano più le schede; lista di ripiego `mentioned-in-the-answer` («Citati nella risposta»/en/de, kind movies|series|mixed). Aggiornati 3 test del vecchio contratto in `tests/web_lists/test_attach_lists.py`
- [x] 2.7 Semplificare le istruzioni in `web_lists/final_output.py` (il modello non è più l'unico garante)
  - log: NESSUNA MODIFICA: le istruzioni di `final_output.py` restano (sono già compatibili e sono prompt di prodotto); il modello non è più l'unico garante grazie a 2.6
- [x] 2.8 Test offline in `tests/web_lists/`: `lists: []`; «Se non l'hai visto, X» non scartata; omonimi; «Her»/«It»/«Noi»/«Lei» senza falsi positivi (parola comune in frase, non titolo); titolo solo in italiano
  - log: nuovo `tests/web_lists/test_scan_answer.py` (7 test: negazione per proposizione, Her/It/Noi/Lei, omonimi, titolo italiano, ordine, nessuna scheda fuori dai risultati)
- [x] 2.9 Esecuzione test offline Fase 2
  - log: `pytest tests` non-integration: 3451 passed, 6 skipped, 1 failed preesistente (test_rebuild_docs)

## Fase 3 – Film citati fuori dai tool (opzionale, costo TMDb)
- [x] 3.1 `TitleRef {title, year?, media_type}` in `web_lists/schema/llm/list_ref.py`
  - log: `web_lists/schema/llm/list_ref.py`: `TitleRef` (source title, media_type, title, year|null, quote, reason) nell'unione `ItemRef`; `item_key.ref_key` per i title; istruzioni di `final_output.py` aggiornate (prompt web: ora dicono di usare `source title` per le opere fuori dai risultati)
- [x] 3.2 Risoluzione in codice con `strict_identity` e `year_after_search` entro il budget locandine; non verificato → nessuna scheda
  - log: `tool/tmdb/enrich.py:resolve_title_refs` (movie_details/tv_details, `strict_identity`, `year_after_search`, `_candidate_result` = titolo uguale e anno ±1, max 6, budget proprio `poster_calls`); non verificato → scartato. Cablato in `app._resolve_title_refs` (dopo la risposta, solo web); le card entrano come step `tmdb_calls` con il titolo del modello come alias
- [x] 3.3 Test offline con transport TMDb finto
  - log: `tests/test_tmdb_title_refs.py` (5 test, transport finto: film+serie risolti, titolo sconosciuto/anno sbagliato scartato, nessuna chiamata senza title-ref, budget/tetto, arrivo fino a `attach_lists` con poster) + 1 test schema in `test_final_output.py`
- [x] 3.4 Esecuzione test offline Fase 3
  - log: suite non-integration 3462 passed, 6 skipped, 1 failed preesistente (test_rebuild_docs); pipelines/wikipedia_series/tests 72 passed

## Fase 4 – Mai più silenzioso
- [x] 4.1 Step di trace `posters` (`resolved` | `no_imdb_id` | `call_limit_reached` | `not_found` | `not_in_answer` | `rejected:<motivo>`)
  - log: step `posters` (`turn.STEP_POSTERS`): `app._poster_rows` raccoglie gli esiti non `matched` degli enricher (no_imdb_id, call_limit_reached, not_found…) + quelli dei title-ref; UNO step, solo web, solo se c'è qualcosa da dire. Il motivo `not_in_answer`/`rejected` NON è nello step: la selezione di `attach_lists` è pura e non emette step; resta nel log
- [x] 4.2 Serializer web + presenter terminale (parità, `tests/test_presenter_parity.py`) e `web_api/contracts/chat_stream.md`
  - log: `presenters/posters_view.py` (it/en/de), `terminal/posters/`, `web/posters/`, registrati in STEP_RENDERERS/STEP_SERIALIZERS; contratto `web_api/contracts/chat_stream.md` (sezione «Opere senza scheda»); `tests/test_posters_step.py` (5 test) e parità presenter verdi
- [x] 4.3 Log `web_api.lists` per le eccezioni oggi ingoiate (`attach_lists`, `_enrich`)
  - log: log `web_api.lists` in `attach_lists` (eccezione + refs malformati) e `logger.exception` in `orchestrator._enrich`
- [x] 4.4 Frontend: verificare/aggiungere segnaposto per `poster_path` nullo (`src/components/Card/template.html`); `npm run lint`, Node 22, ripristinare `dist/` dopo build
  - log: Card ha già il segnaposto per `poster_path` nullo (nessuna modifica); `render.js` del frontend: `postersLines`; `npx eslint` e `prettier --check` OK con Node 22; build/dist non toccati; non provato in un browser
- [x] 4.5 Aggiornare `AGENTS.md` (mappa del codice, `web_lists`, enricher) e `mappa.html` se cambiano file
  - log: `AGENTS.md` (paragrafo «Locandine e schede», limite `awards_ranking`), `mappa.html` (mentions.py, scan_answer.py); NON aggiunti a mappa.html i file dei presenter `posters`

## Verifica finale
- [x] V.1 Suite offline completa di `AGENTS.md` sez. 4 (comando lungo) + test nuovi
  - log: suite offline: 3462 passed, 6 skipped, 1 failed preesistente (`test_rebuild_docs`, fallisce anche su main pulito)
- [x] V.2 `tests/test_presenter_parity.py`, `tests/web_api`, `tests/test_tool_package.py`
  - log: parity, web_api, tool_package verdi (inclusi nella suite)
- [x] V.3 valutazione live (12 domande) – prova nel browser NON fatta
  - log: live autorizzato dall'utente (12 domande, percorso web, Qdrant locale via tunnel, solo lettura): 11/12 con schede e locandine al primo giro (RAG, cinema_sql ×4, tmdb, serie, omdb, wikidata→cinema_sql, negazione, mixed). Difetti trovati e corretti: (a) `/find` di un id serie restituiva prima un movie spurio (Handmaid's Tale) → `_outcome_of_the_title`; (b) omonimi (Parasite 1982/2019) con anno dopo il titolo originale → `YEAR_REACH` 30 caratteri stessa riga. Rieseguiti series/mixed/short_title: schede complete, nessuno step posters. Resta: `Blade Runner 2049` (relazioni Wikidata/cinema_sql senza id) senza scheda; il modello non ha mai usato `source: title` in 12 turni (nessun caso lo richiedeva davvero, tranne quello). Browser non provato

## Log
(vuoto)

## Aggiunta: relazioni senza id (richiesta dell'utente)
- [x] R.1 `cinema_sql.relations`: `_with_ids` sulle righe (ids dal DB, nessuna chiamata TMDb); test su DB reale `test_related_works_carry_the_ids_the_poster_cards_are_looked_up_by`
- [x] R.2 `tool/tmdb/enrich.py:cited_works_without_id` (titolo + `kind` film/serie, senza imdb/tmdb id, nominato a parole intere nella risposta, anno come vincolo) → `resolve_title_refs(extra=)` (stesso budget/tetto, `strict_identity`, anno ±1); le card entrano come step `tmdb_calls` e arrivano alle liste tramite `scan_answer`; QID Wikidata verificato: disponibile solo come `id` delle relazioni Wikidata, inutilizzabile con TMDb
- [x] R.3 test offline in `tests/test_tmdb_title_refs.py` (3: solo i citati e senza id; relazione → ricerca titolo → scheda con locandina via `attach_lists`; anno sbagliato non indovinato)
  - log: suite non-integration 3541 passed, 6 skipped, 1 failed preesistente (`test_rebuild_docs`); live: «Blade Runner è tratto da un libro?» → schede Blade Runner e Blade Runner 2049, nessuno step posters
