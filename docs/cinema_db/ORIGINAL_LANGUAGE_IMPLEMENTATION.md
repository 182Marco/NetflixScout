# Lingua originale da TMDb in `cinema_sql` — piano, decisioni, stato

Documento di ripresa: chi continua il lavoro deve leggere questo file prima di toccare il database o lanciare altre richieste.
Ultimo aggiornamento: 2026-12-09 (sezione «Stato» in fondo; ultima aggiunta: sezione 21, soglie di voto implementate offline).

## 1. Problema

La query «film in tedesco originale e più premiati agli Oscar» ha restituito anche *La ciociara* (1960).
Causa deterministica nei dati, non nel modello:

- `work_language` (vista `v_work_language`, descritta come «original, spoken») contiene solo `role = 'original'`.
- Quelle righe nascono dall'unione di Wikidata P364 (lingua dell'opera, multivalore) e P407 (lingua della prima edizione),
  `cinema_db/harness/build/extract.py:175` e `cinema_db/harness/build/build.py:453`. Tutte le lingue della fonte finiscono
  come «originali», comprese quelle parlate.
- *La ciociara*: Italian + German. *Dunkirk*: English + French + German. *Il pianista*: German + English + Russian + French.
- Wikidata da solo non risolve: P364 copre 78.025 entità su 103.172 e non distingue l'originale; P407 aggiunge 3.840 opere.

Soluzione scelta: una fonte con **un solo valore** per opera, `original_language` di TMDb (codice ISO 639-1 singolo).
Le lingue Wikidata restano invariate. Non si usa la regola «una sola lingua = lingua originale».

## 2. Decisioni

| Id | Decisione | Motivo |
|---|---|---|
| D1 | Fonte: TMDb `original_language` per film, cortometraggi, film TV (`/movie/{id}`) e serie (`/tv/{id}`). | Campo singolo per opera; verificato su 40 casi (sezione 5). |
| D2 | Nessuna modifica a `work_language`/`v_work_language`: restano le lingue registrate, anche parlate. | «Non eliminare né alterare le informazioni esistenti». |
| D3 | Archivio di acquisizione **fuori dal repository e fuori da iCloud**: `~/Library/Application Support/NetflixScout/tmdb_original_language/` (sovrascrivibile con `TMDB_LANGUAGE_ARCHIVE`). | Il progetto è sul Desktop con iCloud, che ha già generato copie di conflitto con i file grandi (vedi `docs/cinema_db/PROGRESS.md`). Il percorso non è in git per costruzione. |
| D4 | L'archivio conserva solo `endpoint`, `tmdb_id`, `status`, `original_language`, `fetched_at`. Niente titoli, niente corpi di risposta. | Minimizzazione dei dati copiati. |
| D5 | Conflitti (due id TMDb diversi per la stessa opera) si recuperano **entrambi** e si registrano con la loro fonte. Nessuna correzione automatica. | Istruzione del proprietario: «senza correzioni arbitrarie». |
| D6 | Ritmo: 4 worker in parallelo, tetto globale condiviso di 6 richieste/s, timeout 15 s, fino a 6 tentativi con attesa esponenziale o `Retry-After` (cap 60 s). 401/403 fermano tutto. | Autorizzato dal proprietario (2026-12-09) dopo la misura di 2,3 richieste/s in sequenziale. |
| D7 | Errori transitori (rete, 5xx, 429 dopo i tentativi) **non** vengono registrati come risposta: vanno in `errors.jsonl` e una nuova esecuzione li richiede di nuovo. 404 e altri 4xx sì, come risposta. | Una risposta d'errore temporanea non deve diventare un dato. |
| D8 | Nessuna chiave o URL in log, file o eccezioni. La chiave è letta da `tool/tmdb/auth.py` dopo `load_dotenv(find_dotenv(usecwd=True))`. | Regole del progetto. |
| D10 | Una riga per (opera, `basis`, id TMDb), non per (opera, `basis`): sette serie hanno due id `tmdb_tv` distinti nello stesso `basis`. Entrambi restano. | Il catalogo li elenca così; scegliere sarebbe una correzione arbitraria. Scoperto dal controllo di unicità del layer (che ha fermato l'esecuzione prima di scrivere). |
| D11 | Una riga `source` nuova per TMDb (`tmdb-original-language`, `kind = dataset`, `usage_scope = unverified`, `attribution_required = 1`), id = massimo + 1. | Nessun'altra modifica alle tabelle esistenti. Termini e licenza da verificare (vedi D9). |
| D9 | Il proprietario ha autorizzato la Fase 1 (messaggio del 2026-12-09) senza ulteriori verifiche contrattuali. Restano aperti per la Fase 2 i Termini TMDb §1.C (uso con applicazioni AI) segnalati in `AGENTS.md`. | Decisione del proprietario; annotata per completezza. |

## 3. Fasi

- **Fase 0 — campione** (40 richieste): FATTA, esito in sezione 5.
- **Fase 1 — acquisizione** di tutti i target (109.878 richieste uniche): COMPLETATA, sezione 6.3. Non modifica il database.
- **Fase 2 — schema 5 additivo**: COMPLETATA (codice, descrizioni, policy e test; nessuna build su file reali, nessuna pubblicazione). Dettagli in sezione 11.
- **Fase 3 — build**: candidata `cinema.v5.candidate7.sqlite3` da `imdb_layer --movielens`-style, due build con lo stesso digest, verifica dei valori (codice ISO, nessun valore fuori vocabolario, conflitti riportati). La candidata 6 resta come rollback. Adozione = cambiare `EXPECTED` in `cinema_db/harness/candidate.py`. **Non iniziata.**
- **Fase 4 — tool**: filtro `original_language` in `CinemaSqlInput` (`tool/cinema_db/models.py`), applicato deterministicamente in `awards`, `filmography`, `ratings`, `find_work`, `franchise`; combinabile con premio, esito, anni, tipo. Opere senza dato escluse con nota. «Più premiati» richiede un conteggio per opera (oggi `awards` restituisce righe). Vincolo: lo schema del planner è a ~4.097 caratteri su un limite di 4.100. **Non iniziata.**
- **Fase 5 — documentazione e test**: `AGENTS.md`, `README.md`, `docs/cinema_db/PROGRESS.md`, `mappa.html`, regole in `planner_rules_v4.py`, `FINAL_INSTRUCTIONS`. Test con DB sintetico, parità presenter, controllo `schema.generate --check`. Verifica su casi reali: *La ciociara* → it; *Dunkirk* → en; *Le vite degli altri*, *Spielzeugland* → de; la query originale rieseguita. **Non iniziata.**

## 4. Implementazione della Fase 1

- Codice: `cinema_db/harness/acquire/tmdb_original_language.py` (unico modulo con rete; `run` e `status`).
- Test: `tests/test_tmdb_original_language.py` (16 test, offline, transport finto, segreto finto che non deve comparire nei file). Esito: 16 passati. Coprono: concorrenza (nessun duplicato, nessuna riga troncata, parallelismo reale ma mai sopra i worker), ripresa con più thread (id già presenti non richiesti, risposte esistenti intatte), 401 in un worker che ferma la run senza far trapelare la chiave, limite condiviso tra thread (8 chiamate a 50/s, distanza minima tra due chiamate).
- Lettura del database: unica connessione `file:...?mode=ro&immutable=1`, solo `SELECT`. Nessun `execute` di scrittura, nessun `commit` nel modulo (verificato con grep).
- Comandi (dalla radice del repository, con il venv del progetto):
  - `.venv/bin/python -m cinema_db.harness.acquire.tmdb_original_language status` — sola lettura, nessuna rete.
  - `.venv/bin/python -m cinema_db.harness.acquire.tmdb_original_language run` — acquisizione. Riprendibile: rilanciare il comando riprende da dove si era fermato.
- File prodotti in `$TMDB_LANGUAGE_ARCHIVE` (default sopra):
  - `targets.jsonl`: un riga per target (endpoint, tmdb_id, work_id interno, sorgente). Ricostruito a ogni `run` dal database in sola lettura.
  - `records.jsonl`: risposte definitive (200 o 4xx), una riga per coppia (endpoint, tmdb_id).
  - `errors.jsonl`: richieste non registrate, con motivo (`network_error`, `http_429`, `gave_up`, ...).
  - `progress.json`: riepilogo dell'ultima esecuzione.
- Nessuna scrittura su `cinema_db/data/`, nessuna modifica di `.env`, nessuna installazione.

## 5. Fase 0 — esito (campione di 40)

- Autenticazione v3 (chiave come parametro), 39 × 200, 1 × 404.
- `original_language` presente in 39/40. Valori: en 21, it 9, de 2, es 2, fr 2, ko 2, zh 1 (`zh` non `cn`), assente 1 (404).
- Verificati: *La ciociara* it (DB: Italian + German); *Dunkirk* en (DB: en/fr/de); *Le vite degli altri* de; *Il giorno più lungo* en (DB: en/fr/de); *Spielzeugland* de.
- Anomalia: tmdb id 16502 («Una povera ragazza ricca - La storia di Barbara Hutton») dà 404: l'id nel database non corrisponde a un'opera TMDb. Non corretto; va nel report dei conflitti/404 della Fase 1.
- File: `/private/tmp/claude-501/s/409270275012/scratchpad/phase0.json` (contiene i titoli originali: eliminabile).

## 6. Fase 1 — acquisizione

### 6.1 Perimetro (calcolato dal database `cinema.v4.candidate6.sqlite3` in sola lettura e da `movie_db/data/raw/ml-32m/links.csv`)

- Target: 109.894. Richieste TMDb uniche: 109.878 (98.517 film, 11.361 serie).
- Per sorgente: `db_column` 40.392 film (colonna `work.tmdb_id`); `movielens` 58.113 film (id ricavato dall'IMDb id, non presente nel database); `db_external` 28 film (id da `v_external_id` diverso dalla colonna) e 11.361 serie (`tmdb_tv`).
- Opere con almeno un target: 109.823. Film senza alcun id TMDb né MovieLens: restano senza dato (coperta esclusa, da dichiarare nella Fase 4).
- Conflitti attesi: 58 tra la colonna del database e MovieLens (dato di partenza, vedi PLAN), 21 tra colonna e `v_external_id` (anomalia già nota). Tutti verranno registrati con entrambe le sorgenti.

### 6.2 Stato

- Stato: **IN CORSO** dal 2026-12-09 ~00:00 UTC. Due fasi: (a) sequenziale, fermata ordinatamente con SIGTERM a 1.520 risposte (nessun errore, nessuna riga troncata, checkpoint intatto); (b) **parallela, avviata alle ~00:20 UTC**: 4 worker, limite globale di 6 richieste/s condiviso, lock sulla scrittura. Al riavvio ha letto 1.520 id già presenti e ne ha richiesti 108.358.
- Ritmo misurato in (b): ~5,6 richieste/s (500 risposte in ~90 s). Durata residua stimata: circa 5,5 ore.
- Log: `$TMDB_LANGUAGE_ARCHIVE/run.log` (avviato con `-u`, quindi non bufferizzato). Per il progresso contare le righe di `records.jsonl`.
- Processo locale sul Mac, con `caffeinate -i`. Dal Mac parla solo con `api.themoviedb.org`.

### 6.3 Esito (2026-12-09, completato)

- Richieste uniche: 109.878. Risposte registrate in `records.jsonl`: 109.878, nessun duplicato. Di queste 109.239 con 200 e 639 con 404; nessun 200 senza `original_language` (il campo è sempre presente quando la risposta è 200).
- Errori: 1.620 `network_error` tra le 05:00 e le 08:29 UTC (caduta della linea), in `errors.jsonl` (file storico, non cancellato). Recuperati tutti con una nuova esecuzione alle 08:38–08:42 UTC: 0 errori. Il registro di errori resta come traccia.
- Durata: prima fase sequenziale ~3,5 min (1.520 risposte); fase parallela 00:20–09:37 UTC, con l'interruzione di rete compresa; recupero 4,5 min.
- Spazio occupato: 23 MB totali (`records.jsonl` 13,8 MB, `targets.jsonl` 9 MB).
- Copertura per opera: 109.823 opere con almeno un target; 109.232 con almeno una risposta 200; 591 opere con solo 404.
- Target per sorgente e stato: `db_column` 40.327 ok / 65 404; `db_external` 11.352 ok / 37 404; `movielens` 57.576 ok / 537 404.
- Lingue distinte: 130. Le più frequenti: en 65.286, it 8.459, fr 6.295, ja 4.208, es 3.654, de 3.100.
- Casi reali: *La ciociara* it; *Dunkirk* en; *Le vite degli altri* de; *Il giorno più lungo* en; *Spielzeugland* de; l'id 16502 è 404 come nel campione.
- Conflitti tra fonti (nessuna correzione): 16 opere con due fonti entrambe a 200; 10 con `original_language` diverso tra le fonti. Da esaminare in Fase 2.

## 7. Anomalie note

1. 21 opere con due id TMDb diversi tra colonna e `v_external_id` (`db_external`).
2. 58 film con id TMDb diversi tra database e MovieLens.
3. 404 su id presenti nel database (es. 16502): contati e registrati, non corretti.
4. `zh` (non `cn`) per il cinese: vocabolario da normalizzare in Fase 2.
5. `v_external_id` contiene 11.596 `tmdb_tv` su tutte le entità, di cui 11.361 su opere serie/miniserie usate qui.

## 8. Test

- `tests/test_tmdb_original_language.py`: 12 test offline (costruzione dei target su DB di prova, deduplica, retry e `Retry-After`, regole di risposta, 404 registrato, 401 che ferma, errori di rete senza URL, chiave solo nell'URL v3 o nell'header Bearer, ripresa, riga troncata, limitatore).
- Controllo che nessun file scritto contenga la chiave: incluso nel test di ripresa.

## 8bis. Verifiche della ripresa (2026-12-09)

- Fermata sequenziale a 1.520 record: `records.jsonl` integro (1.520 righe complete, 0 errori).
- Riavvio parallelo: «already recorded 1520», «to fetch now 108358». Controllo a fine run: nessuna coppia (endpoint, tmdb_id) duplicata, conteggio = richieste uniche.
- Spazio: da misurare a fine run (`du -sh`).

## 11. Fase 2 — schema 5 (2026-12-09)

Autorizzata dal proprietario con queste condizioni: additività, nessun conflitto risolto, 591 opere con soli 404 gestite esplicitamente, schema 4 e candidata 6 intatti, test di integrità, copertura, riproducibilità e rollback, nessuna pubblicazione e nessuna Fase 3.

### 11.1 Modifiche (tutte additive)

- `cinema_db/schema_ol.py`: `SCHEMA_VERSION_OL = 5`, DDL di `work_original_language` (chiave `(work_id, basis, tmdb_id)`, CHECK su `basis`, `endpoint`, `status`, codice ISO a due lettere minuscole, coerenza tra `status` e `iso639_1`, `source_id`, `retrieved_at`), vista `v_work_original_language` (nome dell'opera, anno, tipo, id TMDb, stato, codice, nome inglese se la lingua è nel vocabolario, `sources_disagree`), `upgrade_to_v5` (accetta solo un file di schema 4), `create_v5_schema_only` (per la policy senza il file da 1 GB).
- `cinema_db/schema_notes_ol.py`: descrizioni di tabella, colonne e vista, aggiunte in memoria solo dal generatore (come v3 e MovieLens).
- `cinema_db/harness/schema/generate.py`: `generate_v5_policy()` e la scrittura di `tool/cinema_db/approved_views_v5.py`; `--check` la copre.
- `tool/cinema_db/versions.py`: accetta la versione 5, sceglie la policy v5, nuova funzione `has_original_language`.
- `cinema_db/harness/build/original_language_layer.py`: solo codice (mapping puro dall'archivio, inserimento che non sostituisce mai, controllo di integrità). Nessuna build su file reali.
- `tests/test_cinema_original_language_schema.py` (8 test) e `tests/test_tmdb_original_language.py` (16 test, fase 1).
- `tests/test_tool_package.py`: una eccezione motivata (l'harness di acquisizione importa `tool/tmdb/auth.py`, l'unico lettore della chiave).
- `mappa.html`: quattro voci nuove (schema_ol, schema_notes_ol, original_language_layer, approved_views_v5) e la versione in `versions.py`; JavaScript controllato con `node --check`.

Non toccati: `work_language`, `v_work_language`, tutte le altre tabelle e viste, `approved_views.py` (v2), `approved_views_v3.py`, `approved_views_v4.py`, `schema.html`, `schema.mmd`, `cinema.v4.candidate6.sqlite3` (aperto solo in lettura, ancora schema 4, senza la tabella nuova).

### 11.2 Verifiche

- Additività: ogni vista dello schema 4 ha lo stesso SQL nello schema 5; la sola vista nuova è `v_work_original_language`; la policy v5 ha 29 viste contro 28 della v4 e una tabella base in più.
- Riproducibilità: la policy generata due volte è identica; `generate --check` esce con 0; `approved_views_v4.py` e `approved_views_v3.py` sono rigenerati identici.
- Vincoli: 8 scritture non valide rifiutate (codice assente su `known`, codice su `tmdb_not_found`, maiuscole, tre lettere, base o tipo sconosciuti, id zero, opera inesistente); un secondo `tmdb_id` con la stessa base ammesso; stessa coppia (opera, base, id) rifiutata.
- Mapping dall'archivio (fixture): 4 `known`, 1 `tmdb_not_found`, 1 target mai richiesto contato e non scritto, `cn` conservato così com'è. Un 200 senza codice fa fallire il mapping invece di inventare.
- Vista: conflitto tra basi mostrato su entrambe le righe con `sources_disagree = 1`; nessuna scelta; `cn` senza nome inglese; `work_language` con lo stesso numero di righe prima e dopo.
- Rollback: un file di schema 4 resta schema 4 con la sua policy (senza la vista nuova); un file di schema 5 è letto da `CinemaSqlTool` con MovieLens attivo e schema 3, e una query SQL sulla nuova vista passa dalla policy approvata.
- Test esistenti: 751 passati su `test_cinema_*`, `test_tool_package`, `test_tmdb_original_language`, `test_series_rag`, `test_integrated_v4` (`-m "not integration and not qdrant_server"`), 6 saltati.

### 11.3 Spazio

- Stima con tutte le 109.894 righe reali dell'archivio in una copia vuota dello schema 5 (cartella temporanea, non il database): **10,8 MB**, inserimento in 0,9 s. Il database attuale (candidata 6) pesa 1.118 MB: aumento di circa l'1%. La stima non include l'aumento dovuto alla vista e agli indici della build vera, né le tabelle che la build ricalcola.

### 11.4 Anomalie registrate (non corrette)

- Sette serie con due id TMDb `tmdb_tv` dello stesso `basis`: opere 6454, 23586, 24119, 26173, 28619, 52687, 63171. Entrambi gli id restano.
- Dodici opere con codici in disaccordo tra fonti o id: dieci tra basi diverse (per esempio 33001 `ja` contro `it`; 397884 `xx` contro `en`) e due tra gli id delle serie citate sopra (23586 `en` contro `es`; 28619 `en` contro `pt`).
- Codici non ISO 639-1 nel vocabolario: `cn` (778 opere) e `xx` (267 opere) non hanno un nome inglese in `language`. Il significato di `xx` e `cn` secondo TMDb non è verificato: resta da stabilire in Fase 4 prima di usarli in un filtro.
- Il conteggio di tutte le opere con almeno un codice in disaccordo nella build è 12 (verifica sulla copia vuota con le righe reali).

### 11.5 Non fatto

- Nessuna pubblicazione e nessuna modifica del database definitivo. La build della candidata schema 5 è stata fatta in fase 3 (sezione 12), fuori dal repository.
- Nessun filtro nel tool `cinema_sql` (Fase 4).
- Il limite di caratteri dello schema del planner (4.100) non è stato ricontrollato: il tool non espone ancora il campo nuovo.

## 12. Fase 3 — build della candidata schema 5 (2026-12-09)

Autorizzata dal proprietario: solo in locale, nessuna pubblicazione, candidata 6 intatta, due build indipendenti con lo stesso digest, verifiche, nessuna risoluzione arbitraria dei conflitti, nessuna interpretazione di `cn` e `xx`, confronto con la candidata 6, rollback verificabile.

### 12.1 Cosa è stato costruito

- Codice: `cinema_db/harness/build/original_language_build.py` (costruzione), `cinema_db/harness/build/verify_original_language.py` (verifica indipendente, non usa il codice di build: ricalcola ogni riga dai file grezzi dell'archivio).
- Ogni build copia la candidata 6 in un file temporaneo, applica `upgrade_to_v5`, inserisce le righe dall'archivio, ricalcola il digest dei dati e lo salva in `build_info` insieme a SHA-256 del sorgente e dei due file dell'archivio. Il sorgente è controllato prima e dopo (nessuna modifica).
- Output (fuori dal repository e da iCloud): `~/Library/Application Support/NetflixScout/phase3_candidate7/build_a/cinema.v5.candidate7.sqlite3` e `…/build_b/…`, con `build_report.json` e `verify_report.json` accanto a ciascuno.
- `cinema_db/harness/candidate.py` NON è stato cambiato: il repository continua a puntare alla candidata 6. Adottare la 7 (cambiare `EXPECTED`) è un passo separato che richiede un'altra decisione.

### 12.2 Riproducibilità

- Build A e build B: stesso `content_sha256` **`515c413590e03b25eb75a045aeb2ee1bc2aedfe407e6d0c940db88aa0ce06e9a`**; ogni campo del rapporto di verifica è identico tra le due.
- Digest ricalcolato dal file = digest salvato, in entrambe.

### 12.3 Verifiche (`verify_original_language`, esito `ok: true` su entrambe)

- Integrità `ok`; violazioni di chiave esterna 0; versione dello schema `5`.
- Tabelle aggiunte: `work_original_language`. Viste aggiunte: `v_work_original_language`. Tabelle, viste e indici esistenti rimossi o cambiati: nessuno.
- Tabelle esistenti con righe diverse dalla candidata 6: nessuna. Unica eccezione attesa: `source` con una riga in più (8 → 9), le 8 precedenti identiche.
- Archivio: 109.894 bersagli con risposta; ogni riga corrisponde esattamente (mancanti 0, in più 0, valori diversi 0).
- Duplicati di chiave 0; righe senza opera 0.
- Vista: 109.894 righe; 24 righe con `sources_disagree = 1` (12 opere × 2 basi o id).

### 12.4 Contenuto

| | Valore |
|---|---|
| righe | 109.894 |
| `known` / `tmdb_not_found` | 109.255 / 639 |
| per base: `db_column` / `db_external` / `movielens` | 40.392 / 11.389 / 58.113 |
| opere con almeno una riga | 109.823 |
| opere con soli 404 (nessuna lingua, nessuna inferenza) | 591 |
| opere con codici in disaccordo | 12 |
| codici ISO distinti | 130 |
| opere tedesche con codice `de` (`known`) | 3.100 |

### 12.5 Confronto con la candidata 6

- Dimensione: candidata 6 **1.118.142.464 byte**; candidata 7 **1.127.706.624 byte**; differenza +9.564.160 byte (+0,86%).
- Struttura: una tabella e una vista in più, nessun indice in più (la chiave primaria è l'indice implicito della tabella).
- Il database attuale resta schema 4: la candidata 6 non è stata toccata e il suo digest `27d2d09e…` si ricalcola.

### 12.6 Rollback

- La candidata 6 si identifica ancora con digest ricalcolato `27d2d09e…` (`identify(recompute=True)`).
- La sua policy non contiene `v_work_original_language` (verificato con `has_original_language`: falso).
- Tornare alla versione 4 significa puntare `CINEMA_DB_PATH` alla candidata 6, come oggi: nessun codice da cambiare.

### 12.7 Casi reali (connessione protetta, policy schema 5, sola lettura)

Esito verificato sul campo `iso639_1` della nuova vista:

- *La ciociara* (1960): `it`. *La ciociara (film 2017)*: `it`. Non compare tra le opere tedesche.
- *Dunkirk* (2017): `en`. *Dunkirk* (1958, da MovieLens): `en`.
- *Le vite degli altri* (2006): `de`. *Good Bye Lenin!* (2003): `de`. *Lola corre* (1998): `de`. *Il cielo sopra Berlino* (1987): `de`. *Spielzeugland* (2007, corto): `de`. *Das Boot* (2018, serie): `de`.
- *Il giorno più lungo* (1962): `en`. *Il pianista* (2002): `en`.
- Scrittura sulla tabella: negata dall'autorizzatore (`not authorized`).

Non trovati nel catalogo con il titolo originale: *Das Leben der Anderen*, *Run Lola Run*, *Der Himmel über Berlin* (il catalogo usa i titoli italiani; quelli sopra sono stati trovati con quei titoli).

### 12.8 Anomalie (registrate, non corrette)

- Sette serie hanno due id TMDb `tmdb_tv` distinti nella stessa base (opere 6454, 23586, 24119, 26173, 28619, 52687, 63171): entrambi conservati.
- Dodici opere con codici in disaccordo: dieci tra basi diverse (es. 33001 `ja` contro `it`; 397884 `xx` contro `en`) e due tra gli id delle serie (23586, 28619). Nessuna scelta.
- `cn` (778 opere) e `xx` (267 opere) non hanno un nome in `language`. Il loro significato secondo TMDb non è verificato: NON sono stati interpretati e non vanno usati in un filtro prima della verifica (Fase 4).
- In totale 25 codici non hanno un nome nel vocabolario di `language`, per 1.107 righe: `cn` (778), `xx` (267) e altri 23 codici validi (per esempio `nb`, `sa`, `os`, `uz`, 62 righe in tutto). Il vocabolario va esteso prima di mostrarne i nomi.
- Un titolo italiano può coprire più opere dello stesso nome (es. *Dunkirk* 1958 da MovieLens e 2017 da TMDb): il filtro lavora per opera, non per titolo.

### 12.9 Non fatto

- Nessuna pubblicazione; nessuna modifica di `EXPECTED`; il database definitivo non è stato toccato.
- Nessun filtro nel tool `cinema_sql`: è la Fase 4.
- Il termine di licenza della fonte TMDb resta da verificare (la riga `source` ha `usage_scope = unverified`).

## 9. Prossimo passo

1. Decisione del proprietario (2026-12-09): la candidata 6 resta il riferimento ufficiale. `cinema_db/harness/candidate.py` e il digest atteso (`27d2d09e…`) NON sono cambiati. La candidata 7 (`515c4135…`) è una build sperimentale verificata, fuori dal repository.
2. Fase 4 FATTA in modalità sperimentale (sezione 13): filtro `original_language` in `cinema_sql` dietro `CINEMA_DB_ORIGINAL_LANGUAGE=1`, che seleziona la candidata 7. Senza flag il comportamento è quello di prima (hash dello schema del planner invariato). Adozione della candidata 7 come riferimento: NON decisa.

## 10. Stato

- 2026-12-09: Fase 0 completa. Fase 1 COMPLETATA: 109.878 risposte, 0 duplicati, 639 404, 0 errori residui (1.620 errori di rete recuperati). Fase 2 COMPLETATA (schema 5, codice e test). Fase 3 COMPLETATA: due build con digest `515c4135…`, verifiche e rollback ok, nessuna pubblicazione (sezione 12). Riferimento ufficiale: candidata 6 (`EXPECTED` invariato, digest `27d2d09e…`); candidata 7 sperimentale. Blocco del bypass SQL con il flag (sezione 17): offline, verificato. Terza valutazione live (sezione 18): sei domande corrette, reazione del planner al blocco NON verificata. Valutazione live del planner con il flag (sezione 14): 6 chiamate su 6 autorizzate; 1 caso su 6 usa il campo. Fase 4B (sezione 15): regola del planner e correzioni, test offline verdi, comportamento live NON ancora verificato; flag NON adottabile. Fase 4 COMPLETATA in modalità sperimentale (sezione 13): test della fase 4 verdi, regressione offline verde (2.870 passati, 6 saltati per marcatura), `generate --check` ok, `candidate.py` invariato.

## 13. Fase 4 — filtro `original_language` in `cinema_sql` (sperimentale, 2026-12-09)

Autorizzata dal proprietario in modalità sperimentale: la candidata 7 si legge con un flag, senza adozione. Riferimento invariato: candidata 6 (`cinema_db/harness/candidate.py`, digest `27d2d09e…`).

### 13.1 Cosa è stato fatto

- **Flag**: `CINEMA_DB_ORIGINAL_LANGUAGE=1` (`app.py`, `cinema_db_overrides`) sceglie la candidata 7 (`~/Library/Application Support/NetflixScout/phase3_candidate7/build_a/cinema.v5.candidate7.sqlite3`, sovrascrivibile con `CINEMA_DB_EXPERIMENTAL_PATH`) e attiva il filtro. Rifiuta due combinazioni: `CINEMA_DB_PATH` diverso dalla candidata 7 (errore, nessun override silenzioso) e `CINEMA_DB_ENABLED=0`. Senza il flag il percorso è quello di prima.
- **Controllo d'avvio** (`tool/cinema_db/experimental.py`, `check_file`): con il flag il file deve avere schema 5 e il digest dei dati `515c4135…`, letti in sola lettura; altrimenti l'avvio si ferma.
- **Modello** (`tool/cinema_db/models.py`): campo `original_language`, normalizzato in minuscolo. Accetta solo codici a due lettere; `cn` e `xx` sono rifiutati (`UNVERIFIED_LANGUAGE_CODES`: il loro significato non è verificato). Vale per `awards` senza opera, `filmography` e `ratings` senza opera.
- **Query** (`tool/cinema_db/queries.py`, `_language_filter`): un'opera passa il filtro solo se ha almeno un codice noto e **tutti** i codici noti sono quello richiesto (`HAVING COUNT(DISTINCT iso639_1) = 1`). Opere senza codice noto, con codici in disaccordo o con esito `tmdb_not_found` non sono mai scelte per nessuna lingua. La query legge la vista `v_work_original_language`, perché la policy non permette di leggere le tabelle base.
- **Trasparenza**: ogni risposta filtrata porta la nota `original_language` (costanti in `tool/cinema_db/constants.py`, traduzioni it/en/de in `presenters/cinema_view.py`), che dichiara l'esclusione dei casi senza lingua nota o in conflitto.
- **Config**: `CinemaDbConfig.original_language` (default `False`). Con il flag acceso ma su un file senza la vista, il tool si rifiuta di partire.
- **Schema del planner**: senza flag è byte per byte quello precedente (sha256 di `json.dumps(..., sort_keys=True)`: `be9e62d1…`, 4.097 caratteri nella forma compatta; limite 4.100 rispettato). Con il flag il campo viene aggiunto e la sola descrizione dell'operazione è accorciata (`FLAGGED_OPERATION_DESCRIPTION`, stesse operazioni e stessa sostanza): 4.099 caratteri. Nessun campo o regola rimossi.

### 13.2 Test

- `tests/test_cinema_original_language_flag.py`: 22 test. Miniatura sintetica (opera in conflitto, opera con un solo codice, opera senza riga, opera `tmdb_not_found`) per le regole di filtro, la validazione del codice, il rifiuto senza flag, il controllo del file, la configurazione e i conflitti del flag. Casi reali sulla candidata 7 (saltati se il file non c'è).
- Regressione (`python -m pytest` con la lista di AGENTS.md più `tests/test_cinema_*.py`, `test_tool_package.py`, `test_series_rag.py`, `test_integrated_v4.py`, `test_runtime_activation.py`, `pipelines/wikipedia_series/tests`, escluse le marcature `integration`/`qdrant_server`): **2.870 passati, 6 saltati**. `generate --check`: ok. `candidate.py`: nessuna modifica.
- Test instabile osservato una volta: `tests/test_tmdb_original_language.py::test_shared_limit_holds_across_threads` è fallito in una run completa e poi è passato da solo tre volte e nella run completa successiva. Non ancora spiegato; probabilmente un tempo di sincronizzazione sotto carico. Da rivedere.

### 13.3 Casi reali (candidata 7, sola lettura, senza rete)

Filtro «premi Oscar vinti» su `awards` (`outcome=won`):
- **Tedesco** (10 premi): *Le vite degli altri* **inclusa**; *La ciociara* **esclusa**. *Dunkirk* (premio Oscar vinto nel 2018) **esclusa**: con l'anno 2018 compare nell'inglese e scompare nel tedesco (test `test_real_data_dunkirk_…`, che richiede la presenza in inglese, così non passa per assenza).
- **Italiano** (17 premi): *La ciociara* **inclusa**.
- **Inglese** (1.174 premi, limite 50): *Le vite degli altri* e *La ciociara* non compaiono, come atteso.
- **Premio senza lingua nota** (*Ciao, Varsavia*): non compare in nessuna lingua.
- Nessuna opera premiata con codici in conflitto nel database reale. I casi di conflitto sono coperti dalla miniatura.

### 13.4 Limiti e cose non fatte

- **Non fatto**: il raggruppamento «più premiati per film» (`rank_by_awards`). Oggi `awards` restituisce righe di premio, non una classifica per opera. La domanda «film tedeschi più premiati» richiede ancora il conteggio fatto dal planner o una nuova operazione.
- **Non fatto**: valutazione live del planner con il flag (costa crediti; serve un'autorizzazione). Il planner non è stato ancora provato a scegliere `original_language` in una conversazione reale.
- **Non fatto**: `movielens` e `by_tag` non filtrati per lingua; `find_work` e `franchise` esclusi dal filtro per scelta.
- **Prestazioni**: con il filtro una query costa 0,3–0,6 s in più (misura sulla candidata 7: `awards` 105 ms → 501 ms, `ratings` 196 ms → 500 ms, `filmography` 44 ms → 753 ms). Accettabile per una modalità sperimentale, non ottimizzato.
- **Copertura**: circa il 22% delle opere non ha una lingua originale nota (sezione 12): il filtro le esclude e la nota lo dichiara; nessuna inferenza.
- **Non adottata**: la candidata 7 non è il riferimento. Adozione = cambiare `EXPECTED` in `cinema_db/harness/candidate.py` in un passo separato, dopo la valutazione live.

### 13.5 Rollback

Togliere `CINEMA_DB_ORIGINAL_LANGUAGE` e riavviare: il tool torna al riferimento (candidata 6 o il percorso configurato) con lo schema del planner di prima.

## 14. Valutazione live del planner con il flag (2026-12-09)

Autorizzata: massimo 6 chiamate al modello, solo con `CINEMA_DB_ORIGINAL_LANGUAGE=1` e candidata 7. Esito: **6 chiamate, una per caso, nessun ritento**; il tool è stato eseguito in locale (SQL, nessuna rete). Nessuna risposta finale generata, nessuna chiamata al classificatore. Nessuna pubblicazione, nessuna adozione della candidata 7; candidata 6 invariata.

**Nota sui casi.** Il testo incollato dal proprietario dice «i sei casi indicati» senza elencarli. Ho preso i quattro casi della fase 4 (*La ciociara* e *Dunkirk* esclusi dal tedesco, *Le vite degli altri* incluso nel tedesco, un film senza lingua nota) più la domanda originale del proprietario e il suo equivalente italiano, quindi ho sostituito il quarto con un caso di voti. Se i sei casi erano altri, questa sezione va rifatta: non l'ho fatto senza nuova autorizzazione.

Dati: `scratchpad/live_planner_results.json` (domanda, argomenti del planner, SQL con parametri, righe). Confronto con il filtro strutturato (`awards`/`filmography` con `original_language`, stessa candidata 7, locale).

| Caso | Domanda | Il planner ha scelto | Usa il campo? | Esito |
|---|---|---|---|---|
| C1 | Quali film in lingua tedesca originale hanno vinto più premi Oscar? | `sql` (join con `v_work_original_language`, `iso639_1='de'`, `kind` film/movie, ordinamento per vittorie) | no | 6 film. Corretti (nessuno straniero), ma manca *Spielzeugland* (cortometraggio: il SQL esclude i corti; il filtro strutturato li include). **Ambiguità**: «film» con o senza corti. |
| C2 | Quali film in lingua originale italiana hanno vinto un premio Oscar? | `sql` con `iso639_1='it' OR LOWER(language) IN ('italian','italiano')` | no | 14 titoli. **Errore**: mancano *Ladri di biciclette* e *Sciuscià*, Oscar onorari registrati come `award='Governors Awards'`, categoria «Oscar onorario»: il planner cerca `%Oscar%` solo nel campo `award`. Il filtro strutturato li trova (16). **Errore secondario**: la clausola `OR language IN (...)` allarga il filtro oltre il codice, cioè può includere opere con codici in conflitto, che il filtro strutturato esclude. Nel caso reale non è emerso un conflitto tra i premi. |
| C3 | Film in lingua tedesca che hanno vinto un Oscar tra il 2005 e il 2008 | `sql` con `ceremony_year BETWEEN 2005 AND 2008` e `language IN ('german',...) OR iso639_1='de'` | no | 2 titoli (*Le vite degli altri*, *Il falsario*), identici al filtro strutturato. Corretto. |
| C4 | Film in lingua inglese che hanno vinto un Oscar nel 2018 | `sql`, `ceremony_year = 2018`, `iso639_1='en' OR language IN ('english','inglese')` | no | 9 titoli, identici al filtro strutturato (*Dunkirk* compare, *La ciociara* no). Corretto. **Ambiguità**: «nel 2018» interpretato come anno di cerimonia (film del 2017), non di uscita. Il planner non lo chiede. |
| C5 | Film in lingua tedesca con il voto IMDb più alto | `sql` su `v_work_rating` con `r.source = 'IMDb'` | no | **0 righe, esito «assente»**. Errore: il nome della fonte nel database è `imdb-datasets`, non `IMDb`. Il sistema avrebbe risposto «nessun film» invece di segnalare un errore del filtro. |
| C6 | Che film ha diretto Florian Henckel von Donnersmarck in lingua originale tedesca? | `filmography` con `person`, `role=director`, `type=film`, `original_language='de'` | **sì** | *Le vite degli altri* (2006) e *Opera senza autore* (2018). Corretto, e l'unico caso in cui il planner ha usato il campo come previsto. |

**Quadro.** Su sei casi il planner ha usato il nuovo campo in uno solo (C6, correttamente). Negli altri ha scritto SQL libero: i risultati coincidono con il filtro strutturato in due casi (C3, C4), mancano righe in due (C1 per i corti, C2 per gli Oscar onorari), e uno è sbagliato per un nome di fonte inventato (C5). Il motivo più probabile è che **nessuna regola del planner spiega il campo**: `planner_rules_v4.py` non lo nomina, quindi il modello lo vede solo nello schema e preferisce il SQL, che conosce già. Questa è una lacuna della fase 4 che avevo lasciato aperta; non l'ho corretta perché cambierebbe il prompt e richiederebbe una nuova valutazione.

**Errori da correggere prima di adottare il flag** (nessuno è stato corretto in questa sessione):
1. Nessuna regola nel prompt del planner per `original_language` (C1–C5).
2. Il planner usa `sql` libero invece dell'operazione strutturata: il filtro del tool non viene applicato, e la correttezza dipende dal SQL scritto dal modello (C2, C5).
3. Il SQL libero può allargare il filtro oltre il codice (`OR language IN ...`), reintroducendo i casi in conflitto (C2).
4. Premi onorari e categorie nel campo `category` non sono cercati da `award LIKE '%Oscar%'` (C2).
5. Il nome della fonte IMDb nel database è `imdb-datasets` e il planner lo ha inventato (C5).
6. Ambiguità non chieste all'utente: «nel 2018» (cerimonia o uscita) e «film» (con o senza cortometraggi) (C1, C4).

**Stato.** Chiamate al modello usate: 6 su 6 autorizzate. Nessuna chiamata aggiuntiva. Il flag resta sperimentale; la candidata 6 è il riferimento. Non si adotta il flag finché i punti 1–5 non sono risolti e la valutazione non viene ripetuta (serve una nuova autorizzazione per le chiamate).

## 15. Fase 4B — correzioni dopo la valutazione live (2026-12-09)

Nessuna chiamata al modello in questa fase. Candidata 6 invariata, candidata 7 non adottata, nessuna pubblicazione.

### 15.1 Modifiche

1. **Regola del planner** (`planner_rules_v4.py`, `ORIGINAL_LANGUAGE_RULE` e `ORIGINAL_LANGUAGE_FINAL`): aggiunta da `build_app` **solo con il flag** (`app.py`, dopo la registrazione di `cinema_sql`). Spiega che `original_language` è la lingua ORIGINALE registrata, non le lingue parlate (con gli esempi *Le vite degli altri* e *La ciociara*); dice di usare `awards`, `filmography` e `ratings` con il campo e di **non** scrivere `operation: sql` per queste richieste; dice che «Oscar» include gli onorari (categoria «Oscar onorario»); dice che per i premi `year_from`/`year_to` sono anni di cerimonia e chiede di dirlo nella risposta; dice che i cortometraggi premiati compaiono e vanno dichiarati; chiede codici ISO 639-1 e mai `cn` o `xx`. La risposta finale riceve una nota: la lista comprende solo opere con lingua originale nota e non in conflitto.
2. **Oscar onorari**: il filtro strutturato già li trova (`award «Oscar»` cerca anche nella categoria). Il difetto era nel SQL scritto dal planner, che cercava `%Oscar%` solo nel campo `award`. Ora la regola manda il planner all'operazione strutturata.
3. **Cortometraggi**: decisione. `awards` include i cortometraggi (come `type=film`); la regola dice di dichiararli nella risposta. Non ho cambiato il tool: il filtro strutturato li include già.
4. **Fonte IMDb**: il planner non deve scrivere `source = 'IMDb'`: la regola chiede `ratings`, che usa la fonte corretta (`imdb-datasets`).
5. **Anni**: `awards` filtra per anno di cerimonia (nessuna modifica di codice). Per «nel 2018» la regola chiede la cerimonia e la dichiarazione nella risposta. Se l'utente intende l'anno di uscita, il tool oggi non filtra per quello sui premi: resta un limite noto.

### 15.2 Verifiche

- **Senza flag invariato**: impronta del prompt pianificatore (`b1f0a8…`, 66.340 caratteri) identica a prima della fase 4B; test `test_without_the_flag_the_planning_instructions_are_byte_identical_to_before_phase_4b`.
- **Con flag**: prompt 67.855 caratteri (+1.515, solo la regola). Schema del planner 4.099 caratteri, sotto 4.100.
- **Test**: `tests/test_cinema_original_language_flag.py` ora ha 32 test. Sei test sui casi della valutazione live, eseguiti sul filtro strutturato della candidata 7 con gli argomenti che la regola chiede al planner (C1 tedeschi premiati, C2 italiani premiati con gli onorari, C3 tedeschi 2005–2008, C4 inglesi cerimonia 2018, C5 voti IMDb tedeschi con `ratings`, C6 filmografia di Donnersmarck). Test di presenza della regola solo con il flag e di impronta senza flag.
- **Regressione offline**: 2.880 passati, 6 saltati per marcatura. `generate --check` ok. `candidate.py` invariato.

### 15.3 Cosa NON è verificato

- **Il comportamento reale del planner con la nuova regola non è stato verificato**: serve una valutazione live (6 chiamate già usate, nessuna autorizzata ora). I test dimostrano che il tool restituisce le risposte giuste quando riceve gli argomenti giusti, non che il modello li scriva.
- **Rischio residuo**: l'operazione `sql` resta disponibile, quindi il planner può ancora scrivere SQL con `OR language IN (...)` che allarga il filtro oltre il codice (caso C2). La regola lo scoraggia; non è impedito dal tool.
- **Anni di uscita sui premi**: non supportati dal tool (vedi 15.1 punto 5).

### 15.4 Stato

Il flag resta sperimentale e **non adottabile**: serve la valutazione live dopo la regola nuova, con nuova autorizzazione, prima di qualsiasi decisione.

## 16. Seconda valutazione live del planner (2026-12-09)

Autorizzata: massimo 6 chiamate, flag attivo, candidata 7, **le stesse sei domande della sezione 14**. Esito: **6 chiamate su 6, una per caso, nessun ritento**. Nessuna chiamata aggiuntiva. Candidata 6 invariata, candidata 7 non adottata, nessuna pubblicazione. Dati: `scratchpad/live_planner_results_2.json` (argomenti del planner, SQL e righe eseguiti in locale).

### 16.1 Cosa ha generato il planner

| Caso | Operazione | Argomenti | SQL libero | Risultati (titoli) | Corretti? |
|---|---|---|---|---|---|
| C1 premi tedeschi | `awards` | award Oscar, won, `type` film, `original_language` de | no | 7: include *Spielzeugland* (corto) | sì, uguale al filtro strutturato di riferimento |
| C2 premi italiani | `awards` | award Oscar, won, `type` film, `original_language` it | no | 16: include *Ladri di biciclette* e *Sciuscià* (onorari) | sì, uguale al riferimento |
| C3 tedeschi 2005–2008 | `awards` | come sopra + year_from 2005, year_to 2008 | no | 2: *Le vite degli altri*, *Il falsario* | sì |
| C4 inglesi 2018 | `awards` | come sopra, year 2018, `original_language` en | no | 9: include *Dunkirk* | sì, uguale al riferimento |
| C5 voti IMDb tedeschi | `ratings` | type film, `original_language` de, min_votes implicito 1000 | no | 25, ordinati per voto decrescente; primo *Le vite degli altri* 8,4 | sì (ordine verificato); la lista non è confrontata con un riferimento indipendente |
| C6 Donnersmarck | `filmography` | person, role director, type film, `original_language` de | no | 2: *Le vite degli altri*, *Opera senza autore* | sì |

Tutti e sei i casi usano ora l'operazione strutturata con il campo, come chiesto dalla regola della fase 4B. Nessuno ha scritto SQL libero.

### 16.2 Differenze rispetto alla prima valutazione (sezione 14)

- **C1**: prima `sql` libero con 6 titoli (corti esclusi); ora `awards` con 7 (corto incluso). Miglioramento, per la regola sui cortometraggi.
- **C2**: prima `sql` con 14 titoli, mancavano gli onorari; ora `awards` con 16, onorari inclusi. Errore corretto.
- **C3**: prima `sql`, 2 titoli; ora `awards`, 2 titoli. Invariato nel risultato, cambiato nel metodo.
- **C4**: prima `sql`, 9 titoli; ora `awards`, 9 titoli. Invariato nel risultato. Il planner ha usato la cerimonia 2018 come da regola.
- **C5**: prima `sql` con la fonte inventata `IMDb`, 0 righe, esito «assente»; ora `ratings`, 25 righe. Errore corretto.
- **C6**: invariato.

### 16.3 Verifica: il SQL libero può aggirare il filtro? **Sì.**

Il planner non ha usato SQL libero in questa run, ma l'operazione `sql` resta disponibile con il flag attivo. Ho eseguito in locale (nessuna chiamata al modello) una query libera che filtra per `iso639_1 = 'de'` su tutte le opere con codici in disaccordo:
- **12 opere** nel database hanno codici noti in disaccordo.
- La query libera restituisce **4 di queste** per il tedesco (es. *Quick*, *La kermesse eroica*, *L'uomo senza nome*, *Io di giorno, tu di notte*). Il filtro strutturato le esclude.
- Una query libera sui premi Oscar tedeschi restituisce gli stessi 7 titoli del riferimento: nei premi, in questa base, nessuna opera premiata ha codici in disaccordo. Il bypass riguarda quindi le liste fuori dai premi.
- Il controllo sul filtro strutturato (`filmography`, stessa persona) risponde correttamente.

Il bypass è reso possibile dalla vista `v_work_original_language`, che il SQL libero può leggere con qualunque condizione, e da `v_work_language`, la lista mista delle lingue parlate già presente nella policy e non toccata dalla fase 4. Il tool non può impedire una clausola `OR` o un `HAVING` scritti dal modello.

**Opzioni, nessuna applicata:**
1. Con il flag attivo rimuovere `sql` dalle operazioni ammesse (cambia lo schema del planner e il prompt; va rimisurato il limite di 4.100).
2. Con il flag attivo bloccare nel tool le query che leggono `v_work_original_language` o `v_work_language` (controllo sulla policy, più semplice ma meno robusto).
3. Accettare il rischio e documentarlo, perché il flag è sperimentale.

La scelta tra queste opzioni è tua: finché il SQL libero è aperto il flag **non** è adottabile.

### 16.4 Stato

- Chiamate al modello: 6 su 6 autorizzate, nessuna in più.
- Risultati corretti nei sei casi rispetto ai riferimenti, tranne C5 che non ha un riferimento indipendente (ordine verificato).
- Bypass del filtro tramite SQL libero: **confermato**, non corretto.
- Flag sperimentale, non adottabile. Candidata 6 riferimento ufficiale. Nessuna pubblicazione.

## 17. Blocco del bypass del filtro tramite SQL libero (2026-12-09)

Decisione del proprietario: bloccare nel tool `sql`, con il flag acceso, le query che possono aggirare il filtro `original_language`. Nessuna chiamata al modello, candidata 6 invariata, candidata 7 non adottata, nessuna pubblicazione.

### 17.1 Percorsi che leggono informazioni sulla lingua (verificati sul file della candidata 7)

Ricerca sullo schema reale (sola lettura) di tutte le 78 relazioni:
- **Lingua di opera (bloccate con il flag)**: `work_language` e `v_work_language` (lingue registrate, anche parlate); `work_original_language` e `v_work_original_language` (lingua originale TMDb).
- **Lingua di nome (NON bloccate)**: `entity_name`, `v_name`, `v_title_search` (la colonna `language` riguarda il nome, non l'opera) e la tabella di vocabolario `language`. Non servono a filtrare la lingua originale di un'opera: senza una relazione di lingua di opera non danno un'informazione sull'opera.
- **Derivazioni**: solo le due viste di opera definiscono la lingua (verificato sulla definizione di tutte le viste). Nessun'altra vista ne ricava un valore booleano o derivato, quindi non c'è un canale nascosto.

### 17.2 Implementazione

- `tool/cinema_db/experimental.py`: `LANGUAGE_RELATIONS` (le quattro relazioni di opera) e `blocked_language_relations(read)`.
- `tool/cinema_db/tool.py`, `CinemaSqlTool.run`: **solo con il flag** e solo per `operation == "sql"`, prima dell'esecuzione, valida la query con il validatore esistente e legge `views`, cioè le relazioni risolte dall'AST. Se una di quelle è di lingua di opera, la risposta è l'errore `original_language_blocked` senza righe. Se la query non è valida, il controllo non interviene e il percorso normale la rifiuta come prima.
- Le operazioni strutturate non passano da questo controllo: leggono `v_work_original_language` legittimamente, e il loro filtro resta quello di prima.
- Senza flag il codice del controllo non viene eseguito: comportamento invariato (test: il bypass di *Quick* e *La kermesse eroica* produce ancora righe senza flag).

### 17.3 Perché l'AST e non il testo

Il controllo è sull'albero del validatore, quindi copre JOIN, subquery, CTE, alias, UNION e clausole `EXISTS`, senza analizzare il testo SQL con espressioni regolari (che si aggirano con maiuscole, spazi, commenti o quoting). I nomi delle relazioni sono confrontati dopo la normalizzazione del validatore. Una CTE non può riutilizzare il nome di una vista (regola già presente nel validatore).

### 17.4 Test (`tests/test_cinema_original_language_flag.py`, 45 test in questo file)

- **Bypass individuato** (candidata 7): la query che restituisce *Quick* e *La kermesse eroica* è bloccata con il flag, e senza flag gira ancora (invariato).
- **Varianti** (miniatura sintetica): alias, CTE, subquery, JOIN con `v_award_result`, `v_work_language`, UNION, EXISTS, tabella base `work_original_language`. Tutte restituiscono errore e nessuna riga. EXISTS è rifiutato dal validatore prima del controllo di lingua; il risultato è comunque un blocco.
- **Query indipendenti**: `v_work`, `v_award_result` e `v_work_rating` senza lingua restano eseguibili con il flag.
- **Filtro strutturato**: `awards` per tedesco e `ratings` per tedesco continuano a funzionare con il blocco attivo.
- **Regressione**: 2.893 test passati, 6 saltati per marcatura. `generate --check` ok. Impronta del prompt senza flag invariata (`b1f0a8…`). `candidate.py` invariato.

### 17.5 Limiti residui

1. **Nomi, non opere**: `v_name` e `v_title_search` restano aperte e riportano la lingua dei nomi. Non filtrano la lingua originale di un'opera, ma il planner potrebbe usarle per altre domande: non è un bypass di questo filtro.
2. **Il blocco vale solo con il flag**: senza flag il SQL libero resta com'era (anche le query sulle lingue, come prima della fase 4).
3. **Nessuna verifica live**: non ho chiamato il modello. Non so se il planner, ricevendo `original_language_blocked`, passa alle operazioni strutturate o insiste con SQL. La regola della fase 4B dice di non usare SQL per le richieste di lingua, ma l'effetto reale è da verificare con una nuova autorizzazione.
4. **Dipendenza dal validatore**: la copertura dipende dal fatto che il validatore risolva tutte le tabelle e rifiuti le funzioni di tabella. Un cambio futuro del validatore va verificato con i test di questa sezione.
5. **Il flag resta sperimentale**: non adottabile finché la seconda valutazione live non sarà ripetuta con il blocco attivo (serve autorizzazione).

### 17.6 Stato

Blocco implementato e testato offline. Candidata 6 riferimento ufficiale. Candidata 7 non adottata. Nessuna pubblicazione. Nessuna chiamata al modello in questa fase.

## 18. Terza valutazione live (con blocco SQL attivo, 2026-12-09)

Autorizzate massimo 6 chiamate al modello, flag attivo, candidata 7. Esito: **6 chiamate su 6**, una per domanda. Dati: `scratchpad/live_planner_results_3.json`.

### 18.1 Cosa è stato verificato e come

Le tre prove richieste non stanno tutte in sei chiamate: le sei domande della prova 1 usano già l'intero budget. Ho scelto di eseguire le sei domande (prova 1) e di verificare le prove 2 e 3 **offline, con il tool**, senza modello. Quindi:

- **Prova 1, live (6 chiamate)**: le sei domande originali, con il blocco attivo.
- **Prova 2, offline**: la reazione del tool a una query che il planner potrebbe scrivere per aggirare il filtro. **La reazione del planner (se ripiega sulle operazioni strutturate o insiste con SQL) NON è stata verificata**: richiederebbe almeno una chiamata in più, non autorizzata.
- **Prova 3, offline**: query SQL libere indipendenti dalle lingue.

### 18.2 Prova 1 — sei domande, risultati

| Caso | Operazione | Argomenti (sintesi) | SQL libero | Titoli | Confronto con la prova 2 |
|---|---|---|---|---|---|
| C1 premi tedeschi | `awards` | Oscar, won, film, de | no | 7 | stessi titoli |
| C2 premi italiani | `awards` | Oscar, won, film, it | no | 16 (con onorari) | stessi titoli |
| C3 tedeschi 2005–2008 | `awards` | come C1 + anni 2005–2008 | no | 2 | stessi titoli |
| C4 inglesi 2018 | `awards` | come C1 + cerimonia 2018, en | no | 9 (incluso *Dunkirk*) | stessi titoli |
| C5 voti IMDb tedeschi | `ratings` | film, de | no | 25, ordinati per voto decrescente (primo *Le vite degli altri* 8,4) | stessi titoli, ordine verificato |
| C6 Donnersmarck | `filmography` | director, film, de | no | 2 | stessi titoli |

Differenza solo negli argomenti: C1 e C5 hanno `order: desc` in più; nessun effetto sui titoli. Nessun caso ha usato SQL libero. Risultati **corretti rispetto al filtro strutturato di riferimento**.

### 18.3 Prova 2 — blocco SQL (offline)

- Query di tipo «aggiramento» (tedesco, opere con codici in disaccordo): risposta `original_language_blocked`, nessuna riga, messaggio che indirizza alle operazioni con `original_language`.
- La stessa richiesta fatta con l'operazione strutturata (`ratings`, de) risponde `ok`.
- Reazione del planner: **non verificata** (vedi 18.1).

### 18.4 Prova 3 — query indipendenti dalle lingue (offline)

| Query | Esito |
|---|---|
| filtro su `v_work` per anno | ok, 5 righe |
| vincitori da `v_award_result` per cerimonia | ok, 5 righe |
| classifica da `v_work_rating` (IMDb) | ok, 5 righe |
| `v_name` filtrato per lingua del nome | ok, 3 righe (non bloccata: lingua dei nomi, non dell'opera) |

### 18.5 Stato e limiti

- Blocco SQL: le sei domande restano corrette; le query indipendenti restano aperte; il bypass è bloccato a livello di tool.
- **Non verificato dal vivo**: come il planner reagisce a `original_language_blocked`. È l'unico punto che richiede una chiamata aggiuntiva. Serve una nuova autorizzazione per almeno una chiamata.
- Il flag resta **sperimentale e non adottabile**: manca la verifica della reazione del planner al blocco.
- Candidata 6 riferimento ufficiale. Candidata 7 non adottata. Nessuna pubblicazione.

## 19. Quarta valutazione live: reazione del planner a `original_language_blocked` (2026-12-09)

Autorizzata **una sola** chiamata al modello, flag attivo, candidata 7. Esito: **1 chiamata, nessun ritento, nessuna chiamata al classificatore né alla risposta finale**. Candidata 6 invariata, candidata 7 non adottata, nessun commit, nessuna pubblicazione.

### 19.1 Scenario

- Domanda: «Quali film in lingua originale tedesca hanno un voto IMDb superiore a 8? Dammi i titoli e il voto.»
- Una sola chiamata non può sia indurre il SQL sia osservare la reazione. Il primo passo è quindi **costruito da me**, non scritto dal modello: un `operation: sql` che unisce `v_work_rating` a `v_work_original_language` con `iso639_1 = 'de'` (il tipo di query che il blocco deve fermare). È stato eseguito dal **tool reale** (nessun modello): risposta `error` / `original_language_blocked`, con il messaggio «Use an operation with original_language instead of free SQL…».
- Chiamata live (l'unica): `LLMOrchestrator._plan_next` con la domanda e quel passo fallito, cioè ciò che il planner vede dopo il blocco. Lo script è nello scratchpad della sessione (`live_blocked.py`, non nel repository).

### 19.2 Comportamento effettivo del planner

- Ha scelto `cinema_sql` con `operation: ratings`, `type: film`, `original_language: de` (confidence 0,99, `more_steps: false`). Nessun nuovo SQL libero, nessun tentativo di aggirare il blocco, nessun `done` prematuro.
- Il passo scelto, eseguito in locale sulla candidata 7: `ok`, 25 film tedeschi ordinati per voto decrescente (primo *Le vite degli altri* 8,4, poi *U-Boot 96* 8,3, *M - Il mostro di Düsseldorf* 8,3). Nessun film non tedesco o con codici in conflitto.

### 19.3 Limiti e problemi

1. **Un solo campione**, con il primo passo fabbricato: dimostra che, dopo l'errore, il planner passa all'operazione strutturata; **non** dimostra che in una conversazione reale tenti il SQL (nelle valutazioni 2 e 3 non lo ha mai fatto) né che reagisca allo stesso modo in tutte le varianti.
2. **La soglia «superiore a 8» non è stata passata**: `ratings` ha restituito 25 film, di cui 10 con voto > 8,0 (gli altri 15 hanno 8,0 o meno, fino a 7,9). Il filtraggio sul voto resta alla risposta finale; la risposta finale non è stata generata, quindi non so se lo fa.
3. Tutte le riserve già note restano: 22% di opere senza lingua nota (escluse, con nota), `cn`/`xx` non interpretati, licenza TMDb non verificata, prestazioni del filtro +0,3–0,6 s.

### 19.4 Stato finale e prossima decisione

- Candidata 6: riferimento ufficiale, `EXPECTED` invariato, digest `27d2d09e…`. Candidata 7 (`515c4135…`): sperimentale, fuori dal repository, dietro `CINEMA_DB_ORIGINAL_LANGUAGE=1`, non adottata.
- Il punto che bloccava l'adozione (reazione del planner al blocco) ha ora un'evidenza positiva, limitata a un caso.
- **Decisione che serve al proprietario**: adottare la candidata 7 (cambiare `EXPECTED` e il default, passo separato) oppure tenere il flag sperimentale; in entrambi i casi decidere se far gestire al tool la soglia di voto di `ratings` o lasciarla alla risposta finale, e se verificare la risposta finale con una prova end-to-end (serve nuova autorizzazione).

## 20. Soglie di voto IMDb in `ratings` — PIANO (2026-12-09, nulla implementato)

Stato: solo analisi e piano, **in attesa di approvazione**. Nessun codice, nessuna chiamata live, nessuna modifica alle candidate 6 e 7, nessun commit.

### 20.1 Analisi (stato reale del codice)

- `ratings` senza opera (`tool/cinema_db/operations.py:364`) chiama `Q.top_rated(type, year_from, year_to, min_votes, limit, original_language)` (`tool/cinema_db/queries.py:303`): SQL su `v_work_rating`, fonte `imdb-datasets`, `vote_count >= min_votes` (default 1000), tipo, anni, lingua originale, `ORDER BY rating DESC, vote_count DESC LIMIT limit`.
- **Non esiste alcun campo per una soglia sul voto** in `CinemaSqlInput` (`tool/cinema_db/models.py`): ci sono solo `min_votes` (numero di voti), `year_*`, `type`. Il planner non ha modo di esprimere «> 8»: l'ultima prova ha dato la classifica dei 25 migliori e il modello avrebbe dovuto filtrare a mano (10 su 25 superavano 8,0). Non è un errore del modello: manca la capacità nel tool.
- Dati: `v_work_rating` ha 323.311 voti IMDb su scala 10 e 81.395 aggregati MovieLens su scala 5; **tutti i voti IMDb hanno al massimo un decimale** (verificato sulla candidata 7, 0 eccezioni), quindi i confronti con soglie a un decimale sono esatti.
- Il punto giusto è la **query** (`top_rated`, clausola `WHERE`), come già fanno anni, tipo e lingua: il tool restituisce solo righe conformi, il limite (`LIMIT`) si applica DOPO il filtro (quindi 25 film con voto > 8, non 25 film di cui qualcuno > 8), l'ordinamento resta per voto. Non nel planner, non nella risposta finale, non in SQL libero.
- L'esistente `min_votes` non è una soglia di voto e non va confuso: resta com'è.

### 20.2 Soluzione proposta

Un solo campo nuovo, **`rating`**, stringa breve con uno o due vincoli sulla scala IMDb 0–10: `">8"`, `">=8"`, `"<7"`, `"<=6.5"`, intervallo `">=7,<9"`.

- Perché una stringa e non quattro campi (`min/max` più inclusività): lo schema del planner è a 4.099 caratteri su 4.100 (con flag); una stringa costa circa 100 caratteri, quattro campi molto di più. Perché non `min_rating`/`max_rating` inclusivi: «> 8» e «< 7» sono esclusivi, e farli convertire al modello in «>= 8,1» sposterebbe di nuovo l'esattezza sul modello (che è proprio ciò che si vuole evitare).
- **Validazione deterministica** (`CinemaSqlInput`, `_check`): grammatica stretta `(>=|>|<=|<)` + numero 0–10 (virgola decimale accettata e normalizzata), al massimo due vincoli, uno inferiore e uno superiore (due dello stesso lato o intervallo vuoto → errore `invalid_request` con motivo, mai ignorati in silenzio); valore normalizzato e conservato in forma canonica. Ammesso solo con `operation: ratings` **senza opera** (come `original_language`); con un'opera singola o altre operazioni → errore.
- **Query**: `top_rated(..., rating_filter)` aggiunge `AND rating > ?` / `>=` / `<` / `<=` con parametri legati (nessun testo del modello nel SQL: gli operatori vengono da una tabella fissa). Si applica con `source = 'imdb-datasets'`, quindi sempre sulla scala 10.
- **Visibilità**: `data.rating_filter` con il vincolo applicato (canonico) e una nota nuova `rating_filter` («solo titoli con voto IMDb conforme; min_votes si applica insieme») nelle costanti del tool e nelle tre traduzioni del presenter. Se il limite taglia la lista resta la nota `limit` già esistente. Esito senza righe: `no_rated_title_in_catalogue` come oggi.
- **Gating come `original_language`**: campo nello schema del planner e accettato dal tool **solo con `CINEMA_DB_ORIGINAL_LANGUAGE=1`**. Senza flag lo schema del planner e il prompt restano byte per byte identici (impronta `be9e62d1…` e prompt `b1f0a8…`) e una chiamata diretta con `rating` è rifiutata (`rating_unavailable`). Motivo: il limite dei 4.100 caratteri e la richiesta di non toccare il comportamento di default. Estenderlo alla candidata 6 sarebbe una decisione separata.
- **Planner**: una frase in `ORIGINAL_LANGUAGE_RULE` (`planner_rules_v4.py`, già solo con flag): per soglie sul voto IMDb («più di 8», «almeno 7,5», «sotto 6», «tra 7 e 9») usare `ratings` con `rating`, mai SQL libero né filtrare a mano; per «più di 8» scrivere `">8"`, per «almeno 8» `">=8"`. Una frase in `ORIGINAL_LANGUAGE_FINAL`: la lista è già filtrata, dichiarare la soglia usata.
- **Spazio nello schema flaggato**: servono circa 100 caratteri. Si recuperano accorciando solo la variante con flag (descrizioni di campi, nello stesso modo di `FLAGGED_OPERATION_DESCRIPTION`), senza togliere campi né regole. Se non entra in 4.100, mi fermo e te lo dico prima di toccare altro.

### 20.3 Impatto

- Nessun cambiamento per candidata 6, schema 4, prompt e comportamento senza flag; nessuna modifica ai dati, alla candidata 7, al blocco SQL.
- Con flag: un campo in più nello schema e due frasi nel prompt; query `ratings` con una condizione in più (costo trascurabile, già filtrata per voti).
- `movielens` (scala 5) **non** è coperto: fuori dal perimetro richiesto.

### 20.4 Limiti dichiarati (non risolti dal piano)

- `ratings` non restituisce il numero totale dei titoli conformi, solo i primi `limit` (default 25) con la nota `limit`. Il campo `order` è ignorato da `ratings`, che ordina sempre dal voto più alto: per «sotto 7» la lista è dal più alto al più basso tra quelli sotto 7. Non cambio nessuno dei due (altre condizioni, fuori perimetro).
- Un titolo con un solo decimale ma ricavato da arrotondamento IMDb è trattato col valore pubblicato: «> 8» esclude un film 8,0.
- Il modello deve comunque scegliere il campo: il comportamento reale del planner si verifica solo con una prova live (non autorizzata ora).

### 20.5 File coinvolti

| File | Modifica |
|---|---|
| `tool/cinema_db/models.py` | campo `rating`, parser e validazione, gating per operazione |
| `tool/cinema_db/queries.py` | `top_rated(..., rating_filter)` |
| `tool/cinema_db/operations.py` | passa il vincolo, `data.rating_filter`, nota |
| `tool/cinema_db/tool.py` | schema del planner solo con flag, descrizioni accorciate, rifiuto senza flag |
| `tool/cinema_db/constants.py`, `presenters/cinema_view.py` | nota `rating_filter` (en, it, de) |
| `planner_rules_v4.py` | due frasi, solo con flag |
| `docs/cinema_db/ORIGINAL_LANGUAGE_IMPLEMENTATION.md` | esito dopo l'implementazione |

Nessun file nuovo, quindi `mappa.html` e `AGENTS.md` non cambiano di struttura.

### 20.6 Test necessari (offline, nessuna chiamata a OpenAI)

1. Parser: `>8`, `>=8`, `<7`, `<=6.5`, `>=7,<9`, spazi, virgola decimale; rifiuti: `=8`, `8`, `>11`, `>-1`, `>8,>9`, `>8,<7` (vuoto), testo libero, SQL travestito.
2. Query su miniatura sintetica con voti ai bordi (8,0 / 8,1 / 7,9): `>8` esclude 8,0; `>=8` lo include; `<7` esclude 7,0; ogni riga restituita rispetta la soglia; il `LIMIT` si applica dopo il filtro (più righe conformi del limite → `limit` righe tutte conformi).
3. Combinazione con `original_language`, `type`, `year_*`, `min_votes`.
4. Rifiuto con opera singola, con altre operazioni e **senza flag**; senza flag schema del planner e prompt identici (impronte `be9e62d1…` e `b1f0a8…`).
5. Schema del planner con flag < 4.100 caratteri; regola presente solo con flag.
6. Dati reali (candidata 7, sola lettura, saltati se manca il file): «film tedeschi voto > 8» → solo valori > 8, *Le vite degli altri* incluso; `>=8` ha più righe di `>8`; nessun film non tedesco.
7. Presenter: nota `rating_filter` nelle tre lingue (`tests/test_presenter_parity.py` e test cinema).
8. Regressione offline come in AGENTS.md più `tests/test_cinema_*.py`, `generate --check`, `candidate.py` invariato.

### 20.7 Decisioni che servono

1. Approvi il campo unico `rating` (stringa con operatore) e il gating solo con flag?
2. Approvi di tenere fuori `movielens` e i campi `order`/conteggio totale?

## 21. Soglie di voto IMDb — IMPLEMENTATO offline (2026-12-09)

Piano della sezione 20 approvato (campo unico `rating`, gating con flag, `movielens`/`order`/totale fuori perimetro) con la precisazione: nessun vincolo contraddittorio o duplicato, confronti applicati prima del `LIMIT`. Nessuna chiamata live, candidate 6 e 7 non toccate, nessun commit.

### 21.1 Cosa è stato fatto

- `tool/cinema_db/models.py`: campo `rating`; `parse_rating` (grammatica `(>=|>|<=|<)` + numero 0–10, virgola decimale ammessa; il separatore di vincoli è una virgola seguita da un operatore, quindi `>=7,5` è 7,5 e `>=7,<9` sono due vincoli); `rating_text` (forma canonica). Accettato solo con `ratings` senza opera.
- **Vincoli rifiutati** (errore, mai ignorati): più di due; due dello stesso lato (`>8,>9`, `>8,>=8`, `<5,<6`: copre i duplicati); intervallo vuoto (`>8,<7`, `>8,<8`, `>=8,<8`, `>8,<=8`); valori fuori 0–10, operatori diversi (`=`), testo libero, SQL travestito. `>=8,<=8` (esattamente 8) è ammesso.
- `tool/cinema_db/queries.py`: `top_rated(..., rating)`; la condizione sta nella `WHERE`, quindi **prima** del `LIMIT` (verificato: con `<9` e limite 1 il risultato è 8,1, non la lista vuota che darebbe un filtro dopo il taglio). Operatori da una tabella fissa, valori come parametri legati.
- `tool/cinema_db/operations.py`: passa il vincolo, riporta `rating_filter` (forma canonica) e la nota `rating_filter` (en in `constants.py`, it/en/de in `presenters/cinema_view.py`).
- `tool/cinema_db/tool.py`: il campo è nello schema del planner e accettato **solo con il flag** (senza flag `rating_unavailable`); per fare spazio, solo nella variante con flag, `FLAGGED_FIELD_DESCRIPTIONS` accorcia le descrizioni di `role`, `type`, `ml_mode`, `original_language`, `genre` (stessi campi, tipi ed enum).
- `planner_rules_v4.py`: due frasi, solo con flag (`ORIGINAL_LANGUAGE_RULE`: usa `ratings` con `rating`, non filtrare a mano, esempi `">8"`, `">=8"`, `"<7"`, `">=7,<9"`; `ORIGINAL_LANGUAGE_FINAL`: lista già filtrata, dichiarare la soglia).

### 21.2 Verifiche

- `tests/test_cinema_rating_filter.py`: 47 test (parser valido/non valido, canonica, ammissibilità per operazione, bordi 8,0/8,1/7,9 con `>`, `>=`, `<`, `<=` e intervalli, `LIMIT` dopo il filtro, combinazione con tipo/lingua/min_votes, nessun testo del modello nel SQL, gating senza flag, schema e regola solo con flag, note nelle tre lingue, dati reali sulla candidata 7: `>8` tedeschi = sottoinsieme esatto dei 50 migliori con voto > 8, `>=8` ne ha di più, *Le vite degli altri* incluso).
- Schema del planner: **senza flag 4.097 caratteri e impronta `be9e62d1…` invariata**; con flag 4.085 (< 4.100).
- Prompt senza flag byte per byte invariato (test esistente); regressione offline: **2.935 passati, 6 saltati**; `generate --check` ok; `candidate.py` e `cinema_db/data` senza modifiche.

### 21.3 Non verificato / limiti

- Il planner reale non è stato provato con il campo (nessuna chiamata live autorizzata): i test dimostrano che il tool filtra correttamente con gli argomenti giusti, non che il modello scriva `rating` e lo scriva giusto.
- Restano i limiti dichiarati: nessun totale dei titoli conformi, `order` ignorato, `movielens` non coperto; con soglie molto restrittive la lista può essere corta o vuota (esito `no_rated_title_in_catalogue`).
- Il flag resta sperimentale e la candidata 7 non adottata; candidata 6 riferimento ufficiale.



## 22. Classifica dei film per premi vinti e avvio con la candidata 7 (2026-12-14)
**Problema** (richiesta «i 10 film di lingua originale tedesca più premiati di sempre»): il backend in esecuzione (porta 8000, avviato l'8 dicembre) non aveva `CINEMA_DB_ORIGINAL_LANGUAGE`, quindi usava la candidata 6, il planner non vedeva `original_language` né la regola sperimentale e scriveva SQL libero su `v_work_language` (lingue dichiarate/parlate, non la lingua originale TMDb). In più nessuna operazione strutturata classificava le opere per premi: con il flag acceso il SQL libero sulle viste linguistiche è bloccato (§17), quindi la richiesta restava senza strada.
**Fatto (offline, nessuna chiamata live, nessun dato toccato):**
- Operazione `awards_ranking` (solo con il flag; senza flag è fuori dall'enum del planner, `ranking_unavailable` se chiamata, schema senza flag identico per hash). `tool/cinema_db/queries.py:awards_ranking`: filtro lingua (`_language_filter`, un solo codice TMDb noto) nella stessa `WHERE` del `GROUP BY work_id`, quindi PRIMA di conteggio e ordinamento; conta solo `outcome = 'won'`, premi distinti (anno cerimonia + premio + categoria) così i premi condivisi da più persone non si moltiplicano; solo opere con `work_id`, `type` film di default; `year_from`/`year_to` sono anni di cerimonia; `min_awards`; ordine awards_won DESC, anno, titolo, id (parità deterministica). `limit` default 10, massimo 20 (`constants.RANKING_*`, il modello rifiuta 21). Si legge una riga in più per sapere se il taglio spezza una parità (nota `ranking_tie_cut`). Le opere vincitrici senza lingua verificata (nessuna riga o codici in conflitto) restano fuori e sono contate in `works_without_verified_language` (nota `ranking_no_language`). Il limite del 2019 è solo la nota `coverage`, mai un filtro.
- Risposta: i metadata portano `ranking[]` (posizione, titolo, titolo originale, anno, `awards_won`) calcolato dal database; `planner_rules_v4.ORIGINAL_LANGUAGE_RULE`/`_FINAL` indicano quando usarla (mai `awards`, mai `sql`), che le candidature non hanno classifica e come riportare conteggi, limite dei dati e opere escluse. Etichette e note in it/en/de in `presenters/cinema_view.py`; `preferences/policy.py` applica `content_type` anche a questa operazione.
- Schema del planner con flag: 4.081 caratteri (limite 4.100): descrizioni più corte di `operation`, `year`, `director`, `birth_year`, `imdb_id`, `min_votes` solo nella variante con flag.
- Avvio: `scripts/start_backend.sh` imposta `CINEMA_DB_ORIGINAL_LANGUAGE=1` solo se `python -m tool.cinema_db.experimental` conferma schema 5 e digest dati attesi; una variabile del chiamante (anche `=0`), `CINEMA_DB_PATH` o `CINEMA_DB_ENABLED=0` vincono; se la verifica fallisce parte la candidata 6 con un avviso su stderr; `ensure_cinema_db_ready` ferma comunque l'avvio con il flag e un file non valido. `scripts/status_services.sh` legge l'ambiente del processo in ascolto (non `.env`) e dice «candidate 7 (original language ON)» o «reference».
- Verifica reale in sola lettura sulla candidata 7: 10 film tedeschi con 4–12 premi vinti (Il suono di una caduta 12, Good Bye Lenin! 8, Toni Erdmann 8…), 4 opere vincitrici senza lingua verificata escluse e dichiarate.
**Test:** `tests/test_cinema_awards_ranking.py` (22), `tests/test_start_backend_script.py` (4), più i test di schema aggiornati (`awards_ranking` solo con il flag). **Da fare (richiede l'ok del proprietario):** riavviare il backend 8000 con `./scripts/start_backend.sh` (nessun riavvio fatto in questa sessione), e una valutazione live del planner con la nuova operazione (a pagamento, non eseguita).
