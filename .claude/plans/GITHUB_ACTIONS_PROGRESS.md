# Registro di avanzamento – CI/CD GitHub Actions

Piano: `.claude/plans/GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md`.
Decisioni approvate dal proprietario (2026-12-04): D1–D8 secondo le proposte raccomandate. D7 (verifica dello stile di `mappa.html`) esclusa dalla fase corrente.

## Punto di ripresa (aggiornato il 2026-12-05)

**Dove siamo**: la parte di CI è completa e verde su `main`. La pubblicazione su Oracle Always Free è in preparazione: gli artefatti sono pronti e testati offline (passi A1–A4). **Il prossimo passo richiede te**: il passo O0 (account Oracle Cloud Free Tier, con carta di verifica), poi O1–O3 (VM, regole di rete, dominio). Appena li hai fatti, procedo con O4 via SSH. Dettaglio e proprietari di ogni passo in `GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md`, sezione 10.

Sezione «Fase Oracle» (la CI resta come descritta sotto):

- **A1–A4 (agente, fatti)**: `docker-compose.prod.yml` (immagini GHCR pinnate, solo Caddy pubblica le porte, dati come percorsi su host), `deploy/Caddyfile` (HTTPS, `/api/*` al backend con prefisso tolto, il resto al frontend), `scripts/deploy_remote.sh` (deploy con `up -d`, healthcheck, rollback all'ultimo tag sano; mai `down` né volumi), `scripts/oracle_bootstrap.sh` (una tantum sulla VM: Docker, swap, porte 80/443 nel firewall del sistema, cartelle), `.github/workflows/cd-release.yml` (immagini ARM su runner `ubuntu-24.04-arm`, deploy via SSH nell'environment `production`, spento con `CD_ENABLED`).
- **Verifiche**: 13 test nuovi offline (`test_deploy_script.py` 7, `test_prod_compose.py` 6), con una prova di regressione (rollback rotto → test rosso); `docker compose config` con Docker reale; `caddy validate` con l'immagine ufficiale; `actionlint` exit 0 su tutti i workflow; `ruff` 0.17.6 pulito.
- **Divergenze dal piano**: nessun token per il checkout del frontend (il repo è pubblico); il frontend è costruito nel workflow del backend invece che in quello del frontend, così c'è un solo deploy e un solo tag.
- **Esito CI su `e1f985a`**: `ci-tests`, `ci-lint`, `ci-docker`, `ci-security` verdi; `cd-release` saltato (CD spenta, come previsto).
- **Restano aperti** (tutti dell'utente): O0–O3, O5 (visibilità dei pacchetti GHCR), O6 (quale copia dello storage Qdrant è autorevole), C1–C2 (variabili e segreti).

## Step 0 – Documenti
- Stato: FATTO (2026-12-04).
- File: piano copiato in `.claude/plans/GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md`; questo registro.
- Divergenze: nessuna.
- Commit: nessuno (non richiesti).

## Step 1 – Baseline in clone pulito (nessun commit)
- Stato: FATTO (2026-12-04). Clone in `/private/tmp/claude-501/s/048668176159/scratchpad/baseline/NetflixScout`, venv `.venv` di prova.
- Comando: `python -m pytest -q -m "not integration and not qdrant_server" -p no:cacheprovider -rfE` (Python 3.11.16).
- Dipendenze necessarie: `requirements.txt`, `requirements-pipelines.txt`, `pytest`, `scikit-learn` (vedi divergenze).

### Esiti
| Commit testato | Passati | Falliti | Errori | Saltati | Durata |
|---|---|---|---|---|---|
| `831f135` (origin/main), chiave OpenAI assente | 2954 | 18 | 77 | 99 | 67 s |
| `831f135` (origin/main), `OPENAI_API_KEY=ci-dummy` | 2966 | 6 | 77 | 99 | 65 s |
| `0ad84a0` (HEAD locale), `OPENAI_API_KEY=ci-dummy` | 2974 | 7 | 77 | 99 | 65 s |

### Cause (verificate dai log)
- ~80 errori/fallimenti: dati gitignorati assenti (`pipelines/wikipedia_films/data/...`, `cinema_db/data/*`, `dbVettoriale/`, candidate 6). Attesi in clone pulito; vanno gestiti con `skipif` (D2).
- 11 casi senza `OPENAI_API_KEY`: costruzione del client OpenAI all'import. Con chiave finta spariscono; nessun test ha fatto chiamate reali (tutti passano con la chiave finta, quindi nessuna rete è stata usata; da verificare con un controllo di rete nello step 2).
- `test_start_qdrant_script`: `dbVettoriale/qdrant_openai/storage` assente (atteso).
- `test_web_api_startup::test_qdrant_up_the_app_module_imports`: richiede Qdrant attivo (atteso in CI, da escludere o saltare).
- `test_runtime_activation`, `test_cinema_build*`, `test_cinema_sql*`: candidate 6 assente (atteso).
- **Regressione reale nel codice locale (non CI)**: `tests/test_rag_semantic_smoke.py::test_the_real_film_tool_reaches_the_recording_client_and_an_embedding_failure_is_attributed` passa su `831f135` e fallisce su `0ad84a0`. Causa probabile: commit `e132d21` (il tool RAG film restituisce un esito d'errore invece di propagare l'eccezione), test non aggiornato. Da correggere prima di qualunque PR.

## Divergenze rilevate
1. **Il remoto è indietro di 12 commit**: `origin/main` = `831f135`, HEAD locale = `0ad84a0` (12 commit locali non pubblicati, compreso `e132d21`). La CI vede solo ciò che è pushato: la baseline valida per il workflow è quella del remoto dopo il push.
2. **Dipendenza non dichiarata**: `scikit-learn` è importata da `pipelines/wikipedia_series/phase0/bench_lexical.py` e non è in nessun requirements. Da dichiarare (in `requirements-pipelines.txt`) o da isolare (step 1b).
3. **`requirements-pipelines.txt` necessario** per collezionare i test: il comando del piano lo ometteva. Da aggiungere ai workflow.
4. **`OPENAI_API_KEY`**: i test richiedono una variabile presente anche se non chiamano il servizio. Nel workflow si usa `ci-dummy` (nessun segreto), da confermare con un controllo di rete.
5. Il comando `timeout` non esiste su macOS: usare il timeout del tool o `gtimeout` localmente; in GitHub Actions (Linux) è disponibile.

## Step 1b – Test sicuri offline e skip sui dati (FATTO, 2026-12-04)
- Pubblicati su `origin/main`: `831f135..622c41d` (17 commit, nessun segreto nella scansione).
- Commit: `cbb9282` guardia di rete nei test (`conftest.py` in radice: loopback consentito, ogni altro host blocca in `connect`/DNS); `1a6d293` mock della compattazione nel test lingua (era l'unica chiamata reale a OpenAI); `1bb1dae` il valutatore RAG registra il nome dell'eccezione anche quando il tool restituisce un esito d'errore; `816b3d3` skip solo sui test che leggono dati gitignorati; `622c41d` `scikit-learn==1.9.1` in `requirements-pipelines.txt`.
- Regressione `e132d21`: non è un difetto dell'app. Il commit cambia il tool RAG film di proposito (errore → esito); il test era rimasto indietro. Corretto il valutatore, non il tool.
- **Verifica nel clone pulito (commit 622c41d, senza `.env`, chiave finta `ci-dummy`, guardia attiva)**: 2974 passati, 0 falliti, 0 errori, 183 saltati. I 183 coincidono con i 99 saltati precedenti più i 77 errori e i 7 fallimenti di prima. Tutti i motivi di skip sono dati gitignorati o componenti opzionali (vedi sotto).
- **Controllo di rete (prima della CI)**: con il plugin di audit, un solo test provava a uscire (`test_turn_language`, verso `api.openai.com`, 21 tentativi con retry). Ora è mockato. Con la guardia permanente, nessun test raggiunge l'esterno.
- Motivi di skip (tutti dati assenti): `films.v3.jsonl` (68, skip in `make_inputs`), database cinema candidate 6 e v3 (non versionati), storage Qdrant reale, dump/embedding/audit locali, frontend e Node 22.
- Sul Mac i file esistono (verificato: `films.v3.jsonl` 149 MB, candidate 6 presente), quindi lì i test girano davvero.
- **Divergenza**: sul Mac `127.0.0.1:6333` è un tunnel `ssh` verso un Qdrant remoto. I test che leggono Qdrant parlano quindi con un server esterno (in sola lettura). In CI non c'è il tunnel e quei test saltano.
- **Debito noto, non corretto**: `cinema_db/harness/build/sources.py` hasha il catalogo reale invece di quello passato in `Inputs`. Per questo la build non gira senza il file.
- Piano di `.claude/plans/` e questo registro: non tracciati, non committati (da decidere).

## Punto di ripresa
- Prossimo passo: step 2, `ci-tests.yml` (Python 3.11, `pip install -r requirements.txt -r requirements-pipelines.txt pytest`, `pytest -m "not integration and not qdrant_server"`, `OPENAI_API_KEY=ci-dummy`, nessun segreto).
- Decisioni ancora aperte: committare o no i file del piano; il tunnel Qdrant sul Mac.

## Step 2 – esito reale su GitHub (2026-12-05)
- Primo run `47445850045` (commit `8630d53`): **FALLITO** nel solo passo dei test. Log non leggibile senza login; riprodotto in container `nikolaik/python-nodejs:python3.11-nodejs20` (il runner ha Node 20, il container locale no).
- Causa: `tests/test_cinema_schema_map.py` passava il programma JavaScript come argomento (`node -e`), oltre il limite Linux di 128 KB per argomento. Su macOS non si vedeva. Corretto passando il programma via stdin (`98d6a77`). Nessun cambio di logica.
- Replay completo su Node 20 + Python 3.11: 2971 passati, 0 falliti, 186 saltati; ruff passa.

## Step 8b – branch protection su `main` (IN ATTESA: serve un'autenticazione GitHub, non fatta dall'agente)
- Check da rendere obbligatori (nome del job, come appare nella lista dei check): backend `offline-tests`, `ruff`, `backend-image`, `python-dependencies`, `secrets`; frontend `lint-format-build`, `frontend-image`. Non obbligatori: `npm audit` (solo report).
- Da fare a mano su GitHub (Settings → Branches) oppure con `gh api` autenticato. I nomi vanno verificati nella lista dei check dopo un run recente.

## Esiti dei run (letti dopo il reset del limite API)
- Backend `38595cb` (`main`): `ci-tests`, `ci-lint`, `ci-docker`, `ci-security` **tutti verdi**.
- Frontend: `ci`, `docker`, `security` verdi sui commit `6c9a465` e successivi.
- **Rosso, NON su `main`**: `ci-docker` sul ramo Dependabot `dependabot/docker/python-3.15-slim` (PR del commit `16f4199`, bump dell'immagine base da `python:3.11-slim` a `3.15-slim`). Riprodotto in locale: `numpy==2.2.6` (pinnato) non ha wheel per Python 3.15, pip prova a compilarlo, e l'immagine non ha compilatore (`Unknown compiler(s)`). Il PR **non va unito** così com'è. Opzioni, da decidere: tenere 3.11 (chiudere il PR), oppure alzare prima numpy (e gli altri pin) a versioni con wheel per 3.15 e ripetere il controllo. Non ho modificato nulla su `main`.
- Nota: il registro del clone pulito non è stato aggiornato per gli step 7/8 finché i run non sono stati letti; ora sono letti.

## Step 9 – documentazione (PUBBLICATO: backend `38595cb`, frontend `69af9ea`)
- Backend: `mappa.html` con quinto tab «CI/CD» (`renderCicd`, route `cicd`, nessun CSS nuovo, comandi in `pre.cmd` con «Copia»), voce `.github/` in `TREE`; sezione CI nel `README.md`; riga in `AGENTS.md`. Verifiche: JavaScript della mappa valido (`node --check`), `test_cinema_schema_map` 10 passati e 1 skip preesistente, `test_rebuild_docs` 31 passati.
- Frontend: sezione CI nel `README.md`, Prettier ok.
- Lo stile della mappa (D7) è quello inline esistente: nessuna skill estetica nel progetto.
- Punto di ripresa: esiti dei run di sicurezza (step 7 e 8) da leggere via API quando il limite si resetta; poi step 8b (branch protection, manuale su GitHub) e CD (step 10–13, da attivare solo alla pubblicazione).

## Step 7 – sicurezza backend (PUBBLICATO su `main` in `014d63a`, run in attesa: il limite dell'API anonima di GitHub era esaurito per i miei polling)
- Workflow `ci-security.yml`: `pip-audit -r requirements.txt -r requirements-pipelines.txt` (**bloccante**) e gitleaks v8.21.2 sulla storia completa con `.gitleaks.toml` (**bloccante**). Schedule settimanale (lunedì 06:00 UTC).
- `pip-audit` in locale: **nessuna vulnerabilità nota** nei requirements pinnati.
- Gitleaks in locale: senza config trova 4 candidati, tutti in fixture di test. Verificati a mano senza stampare i valori: placeholder (contengono `test`/`fake`/`0123456789`; il JWT ha solo `alg` e `sub`). Esclusi per percorso (`tests/youtube_support.py`, `tests/test_youtube_auth.py`, `tests/tmdb_support.py`). Con la config: 303 commit, nessun leak. Confidenza alta, non assoluta: chi conosce le proprie chiavi può confrontarle.
- Dependabot backend: pip, github-actions, docker, settimanale, max 3 PR per ecosistema.
- **Divergenza**: Trivy non aggiunto. Il piano lo prevedeva come report, ma le vulnerabilità del base image cambiano ogni settimana: rumore senza azione per un progetto demo.

## Step 8 – sicurezza frontend (repo `marco-m-netflix`, PUBBLICATO su `main` in `5c095c6`)
- `security.yml`: `npm audit --omit=dev --audit-level=high` come **report non bloccante** (`continue-on-error`), decisione D5. Dependabot npm, github-actions e docker.
- Stato reale della audit: 108 vulnerabilità nelle dipendenze di runtime dichiarate, 133 con quelle di sviluppo. Gran parte dalla toolchain di Vue CLI 5 (webpack, ws) e da `@vue/cli`, `npm`, `run`, `serve` messi per errore in `dependencies`. Il bundle è statico (nginx) e non le include. Raccomandazione (non eseguita, non necessaria al funzionamento): spostare quei quattro pacchetti fuori da `dependencies`.

## Step 6 – frontend `docker.yml` (repo `marco-m-netflix`, PUBBLICATO su `main` in `6c9a465`, VERDE su GitHub, run `47449239964`; `ci` run `47449239966` verde)
- Visibilità del repo frontend: **pubblico** (verificato via API). D6: nessun token necessario.
- Divergenza dal piano: il backend **non** fa il checkout del frontend. Il workflow Docker del frontend controlla la propria immagine nel proprio repo. Così i due repo restano indipendenti e non serve un checkout incrociato.
- Workflow: build con buildx e cache GHA (argomenti `VUE_APP_*` vuoti, nessun segreto), avvio del container, attesa di `/`, controllo di `/` e di una rotta SPA (200), container rimosso sempre.
- Verifica locale: build ok (circa 80 s la prima volta), `/` 200, rotta SPA 200, titolo presente, nessun `.env` nell'immagine.
- Punto di ripresa: esito del run; poi step 7 (sicurezza backend: `pip-audit`, gitleaks, Dependabot).

## Step 5 – backend `ci-docker.yml` (PUBBLICATO su `main` in `350ae02`, VERDE su GitHub, run `47448756397`)
- Workflow: `.env` copiato da `.env.example` solo per `docker compose config -q`; build dell'immagine con buildx e cache GHA; controllo che nell'immagine non ci siano `.env` né cartelle dati; import delle dipendenze Python.
- Decisione: nessun avvio del backend in CI. Senza Qdrant e dati, il backend rifiuta di partire per progetto (`web_api/main.py`), quindi `/health` o `/ready` non sono verificabili senza dati. Il controllo dell'immagine e della configurazione è quello che la CI può garantire senza dati.
- Verifica locale: `compose config` ok con `.env` di esempio, fallisce senza `.env` (come previsto); build in 20 s; controllo immagine ok; **controllo negativo**: con un `.env` montato nell'immagine il gate fallisce (exit 1).
- Punto di ripresa: esito del run `ci-docker` su GitHub; poi step 6 (frontend `docker.yml`, con checkout incrociato del repo frontend nel backend: decidere la visibilità, D6).

## Step 4 – frontend `ci.yml` (repo `marco-m-netflix`, PUBBLICATO su `main` in `eb7a037`, VERDE su GitHub, run `47448385017`)
- Commit frontend: `1fd4095` formattati i 4 scss e `.prettierignore` con i 3 documenti (decisione D4); `eb7a037` `.github/workflows/ci.yml` (Node 22 da `.nvmrc`, `npm ci`, lint, format check, build, `paths-ignore` per i documenti).
- Verifica: replay in container `node:22-slim` pulito: install, lint, format:check e build tutti exit 0. Il lint su Node 22 passa (su Node 16 del Mac fallisce per il parser: non è un difetto del codice).
- Scoperta: il nuovo `ci.yml` stesso non superava Prettier (virgolette): formattato.
- Non ancora verificato: il run reale su GitHub.
- Punto di ripresa: esito del run del frontend; poi step 5 (`ci-docker.yml` backend: compose config + build backend + `/health`).

## Step 3 – `ci-lint.yml` + `ruff.toml` (PUBBLICATO su `main`, verde su GitHub in `98d6a77`)
- Regole: solo `E9, F63, F7, F82` (errori reali). Scartati per il principio del progetto demo: F401 (76 import inutilizzati) e il formattatore (606 file da riformattare): sarebbero solo manutenzione cosmetica. Divergenza dal piano approvato, coerente con la regola data sul portfolio.
- Versione ruff bloccata: `0.17.6`.
- Verifica: `ruff check --no-cache .` passa sul repo; un errore vero (nome non definito) viene segnalato.
- Punto di ripresa: verificare il run `ci-lint` su GitHub dopo il push; poi step 4 (frontend `ci.yml`, decisione D4).

## Step 2 – `ci-tests.yml` (PUBBLICATO su `main` in `8630d53`; run GitHub `47445850045` in corso al momento del push)
- Commit: `0df3447` piano e registro; `2bf0aff` tolleranza al warning di OpenBLAS nel controllo di avvio; `f822bed` `.github/workflows/ci-tests.yml`.
- Workflow: `ubuntu-24.04`, Python 3.11, `pip install -r requirements.txt -r requirements-pipelines.txt pytest==9.2.0`, cache e prefetch del tokenizer `cl100k_base` (fuori dai test, la guardia blocca la rete), poi `pytest -m "not integration and not qdrant_server"` con `OPENAI_API_KEY=ci-dummy`. Permessi `contents: read`, nessun segreto, `concurrency` con cancel.
- **Verifica**: passi del workflow ripetuti in container `python:3.11-slim` (Linux) pulito, con `git` installato e cache tokenizer vuota, su export di `HEAD`: **2965 passati, 0 falliti, 192 saltati, ~90 s di test** (più l'installazione).
- Scoperte: (1) `tiktoken` scarica il file al primo uso: la guardia lo ha bloccato in CI, risolto con il prefetch (il Mac lo aveva in cache, per questo non si vedeva). (2) `test_no_chroma` richiede `git`: presente sul runner. (3) Su Linux lo stderr di numpy ha un avviso OpenBLAS prima del nostro messaggio: il test ora lo ignora, le altre asserzioni restano. (4) Un fallimento intermittente di `test_server_down_stops_the_start_with_one_clear_line` è comparso una volta in due suite complete, non riprodotto in 6 esecuzioni isolate: da osservare nelle prossime esecuzioni.
- Non ancora verificato: l'esecuzione reale su GitHub Actions (serve un push).
- **Punto di ripresa**: decidere come verificare su GitHub. Opzione A: push su `main` (la CI parte su main). Opzione B (consigliata dal piano): branch di prova più PR, per vedere il check verde senza toccare main. Poi step 3 (`ci-lint.yml` + ruff, D3).

## Step 3–13
- Stato: non iniziati.
