# Piano: dockerizzare NetflixScout (3 container, compose)

> Copia di lavoro nel repository. È il punto di ripartenza: se le dipendenze si azzerano, si riprende da qui
> (registro in fondo). Ogni passo completato va annotato nel registro, con eventuali divergenze.

## Context
Oggi l'app gira con script locali (`scripts/start_qdrant.sh`, `start_backend.sh`) e `.venv`. Si vuole poterla avviare
ovunque con `docker compose up`, senza ricreare a mano il venv né il binario Qdrant. Scelta già decisa con l'utente:
**3 container**, un'immagine per servizio, dati su volumi.

## Stato del punto di partenza (verificato, sola lettura)
- Nessun `Dockerfile`, `docker-compose*`, `.dockerignore` nel repo.
- Backend: `uvicorn web_api.main:app`, un solo worker (history in memoria), porta 8000. Dipendenze in `requirements.txt` (Python 3.11).
- Qdrant: server 1.20.0 locale (`bin/qdrant`), storage `dbVettoriale/qdrant_openai/storage` (~3,4 GB). Il backend legge l'URL da `VECTORSTORE_QDRANT_URL` (default `http://127.0.0.1:6333`, `app.py:898`).
- DB cinema: `cinema_db/data/cinema.v4.candidate6.sqlite3` (~1 GB), percorso sovrascrivibile con `CINEMA_DB_PATH` (`app.py:910`).
- CORS: `WEB_API_CORS_ORIGINS` (default impostato da `scripts/start_backend.sh`, non dal codice).
- Frontend: repo SEPARATO `../marco-m-netflix` (Vue CLI, `npm run build` → `dist/`, variabili `VUE_APP_*` incorporate a build time).
- Segreti in `.env` (non leggerlo): `OPENAI_API_KEY`, `VUE_APP_TMDB_API_KEY`, `YOUTUBE_API_KEY`, `OMDB_API_KEY`… passati a runtime con `env_file`.

## Decisioni
1. Tre servizi: `qdrant` (immagine ufficiale `qdrant/qdrant:v1.20.0`), `backend` (immagine propria), `frontend` (nginx con `dist/`).
2. Dati e segreti MAI nell'immagine: volumi bind per Qdrant storage e SQLite, `.env` via `env_file`.
3. Un solo Qdrant sullo storage (un secondo va in panic `WouldBlock`): spegnere il Qdrant locale (`nf-stop`) prima di montare lo stesso storage.
4. Backend a un solo worker; nessuna scalatura orizzontale finché la history è in memoria.
5. Nessuna modifica al codice applicativo: tutto via variabili d'ambiente già esistenti.

## Passi (ognuno = un commit; messaggi brevi, minuscoli, in inglese)
0. ✅ Piano scritto in `.claude/plans/docker.md` (questo file).
1. `.dockerignore`: escludere `.venv/`, `.git/`, `.env`, `dbVettoriale/`, `dataset/`, `movie_db/data/`, `pipelines/*/data/`, `cinema_db/data/`, `logs/`, `bin/`, `__pycache__/`, `tests/` (se non servono).
2. `Dockerfile` backend: `python:3.11-slim`, `pip install -r requirements.txt` (layer a parte per la cache), copia codice, utente non root, `CMD uvicorn web_api.main:app --host 0.0.0.0 --port 8000`, `HEALTHCHECK` su `/health`.
3. `docker-compose.yml`: servizi `qdrant` (volume storage, healthcheck su `/collections`), `backend` (`depends_on: service_healthy`, `env_file: .env`, `VECTORSTORE_QDRANT_URL=http://qdrant:6333`, `CINEMA_DB_PATH` su volume read-only, `WEB_API_CORS_ORIGINS`), `frontend` (porta 8080).
4. Frontend: `Dockerfile` multi-stage (node → `npm run build` → `nginx`) nel repo `marco-m-netflix`, oppure contesto esterno nel compose; l'URL dell'API passa come build arg `VUE_APP_*`.
5. Documentazione: sezione Docker in `README.md`, riga in `AGENTS.md`, albero in `mappa.html` se aggiunge file. Nessuna menzione di `.env`.
6. Verifica end-to-end (sotto) e aggiornamento del registro.

## Verifica
- `docker compose config` (sintassi, offline).
- `docker compose build backend` e controllo della dimensione immagine (nessun dato dentro: `docker run --rm IMG du -sh /app`).
- `docker compose up -d qdrant backend`: `curl localhost:6333/collections` elenca `wikipedia_films_it_v3` e `wikipedia_series_it_v1`; `curl localhost:8000/health` → `{"status":"ok"}`.
- Test offline nel container: `pytest -m "not integration and not qdrant_server"` (nessuna chiamata a API a pagamento).
- Prova dal browser sul frontend (8080): un messaggio, controllo CORS. **Richiede permesso**: consuma crediti OpenAI/TMDb.

## Rischi / punti aperti
- Storage Qdrant di 3,4 GB creato da 1.20.0 locale: l'immagine ufficiale deve essere la stessa versione, altrimenti il formato può non aprirsi.
- Bind mount su macOS (Docker Desktop) più lento per Qdrant: valutare volume nominato + copia.
- `YOUTUBE_API_KEY` e quote: nessuna chiamata live senza permesso.
- Frontend in repo diverso: decidere dove vive il suo Dockerfile (proposta: nel suo repo).

## Registro avanzamento
Aggiornare dopo OGNI passo. Formato: data · passo · esito · divergenze dal piano · file toccati · stato di ripresa.

| Data | Passo | Esito | Divergenze | File | Ripresa |
|---|---|---|---|---|---|
| 2026-12-04 | 0 · Piano scritto | fatto | Il piano era stato scritto prima in `~/.claude/plans/…` (file di sessione); copiato nel repo come punto di ripartenza | `.claude/plans/docker.md` | — |
| 2026-12-04 | 1 · `.dockerignore` | fatto | Escluse anche `pipelines/`, `tests/`, `docs/`, `mappa.html` (non servono a runtime: 405 MB di `pipelines/wikipedia_films` senza `data/`, es. `benchmark/results/*.npy`). I test NON girano nell'immagine: girano sull'host con `.venv` (il piano prevedeva `pytest` nel container). | `.dockerignore` | — |
| 2026-12-04 | 2 · `Dockerfile` backend | fatto, build ok | Immagine `netflixscout-backend:dev`, 410 MB, utente non root uid 10001, `HEALTHCHECK` su `/health`, `--workers 1`. Verificato: nessun dato/`.env` dentro; import dell'app raggiunge il controllo Qdrant (atteso). Su Colima (VM x86_64, QEMU) la prima build ha richiesto ~4 min. | `Dockerfile` | — |
| 2026-12-04 | 3 · `docker-compose.yml` | fatto (qdrant + backend healthy) | DIVERGENZA da decisione 2: lo storage Qdrant NON è un bind mount ma un **volume nominato** `netflixscout_qdrant_storage`, riempito una volta copiando `dbVettoriale/qdrant_openai/storage` (4,4 GB, owner 1000). Motivo: Colima usa `mountType: sshfs` (QEMU), non affidabile per i file di Qdrant. Il DB cinema resta un bind **read-only** (`:ro`, nessun WAL). Il frontend è rimandato al passo 4 (il piano lo metteva qui). Qdrant locale spento durante la copia. Altre divergenze: (a) healthcheck Qdrant con `bash` e `/dev/tcp` (la `sh` dell'immagine non lo ha); (b) backend pubblicato su `127.0.0.1:${BACKEND_PORT:-8010}`, perché la porta 8000 dell'host è occupata da un tunnel `ssh`; (c) **immagine backend non partiva**: `fastapi 0.162` telemetry va in `TypeError` con `opentelemetry-api 1.46` (uscita dopo, risolta dal resolver di pip nel container) → `constraints.docker.txt` blocca i pacchetti `opentelemetry-*` alle versioni dell'host (1.45.0), `requirements.txt` invariato (AGENTS: nuove dipendenze/pin si chiedono). Ripresa: `docker compose up -d`; `curl 127.0.0.1:8010/health`. | `docker-compose.yml`, `constraints.docker.txt`, `Dockerfile`, volume `netflixscout_qdrant_storage` | Stato: Qdrant healthy, backend healthy su 8010, CORS da `localhost:8080` ok. |
| 2026-12-04 | 4 · frontend | fatto (nel repo `marco-m-netflix`) | Dockerfile multi-stage `node:22-alpine` → `nginx:1.27-alpine` con `nginx.conf` (SPA fallback) e `.dockerignore`. Il frontend nel compose usa `../marco-m-netflix` come contesto. `VUE_APP_CHAT_API_URL` = `http://localhost:${BACKEND_PORT}`. **`VUE_APP_TMDB_API_KEY` finisce nel bundle pubblico** (come già accade con il sito statico): da decidere se restare così. | `marco-m-netflix/Dockerfile`, `nginx.conf`, `.dockerignore`, `docker-compose.yml` | Stato: `http://localhost:8080` 200, URL backend presente nel bundle. |
| 2026-12-04 | 5 · documentazione | fatto | Aggiunti `Dockerfile`, `docker-compose.yml`, `.dockerignore`, `constraints.docker.txt` in `mappa.html` (3 controlli: sintassi JS ok); sezione «Docker» nel README; riga in AGENTS.md. | `README.md`, `AGENTS.md`, `mappa.html` | — |
| 2026-12-04 | 6 · verifica | parziale (vedi riga 7) | Fatto: build, health, CORS, bundle. NON fatto (serve permesso o non richiesto): test pytest (girano sull'host), prova di un messaggio reale nel browser (consuma crediti OpenAI/TMDb). | — | Eseguire i test sull'host: `python -m pytest -m "not integration and not qdrant_server" -q`. |
| 2026-12-04 | 7 · commit e Colima | fatto | Commit autorizzati: NetflixScout tre (`8df5335` backend, `035a5fd` compose, `0f77bd5` documentazione e piano); `marco-m-netflix` uno (`b647b7d` frontend). Chiave TMDb nel bundle: accettata come scelta. Colima: `mountType` da `sshfs` a `9p` (`~/.colima/default/colima.yaml`), riavviata; il volume `netflixscout_qdrant_storage` è sopravvissuto. Stack riavviato: backend healthy su 8010, frontend 200, CORS ok. Rimosso `.DS_Store` (copiato da macOS) dal volume. | `~/.colima/default/colima.yaml`, commit sopra | — |
| 2026-12-04 | 8 · test offline sull'host | 3140 passati, 6 saltati, 2 falliti | (a) `test_cinema_views_security` (timeout di performance su query su DB grande): passa al secondo run, flaky. (b) `test_rag_infrastructure_real` e `run_rag_infra_check`: 20/22. Causa osservata: entrambe le collezioni Qdrant nel container hanno status **`grey`** invece di **`green`**. Conteggi, vettori indicizzati, configurazione HNSW e versione (1.20.0, stesso commit) sono uguali. Il binario locale su una copia dello stesso storage (porta temporanea 6401) dà **`green`**. Copia verificata: 3125 file con le stesse dimensioni. Non risolto: ipotesi aperte = differenza di ambiente del container (filesystem del volume, percorsi, stato del cluster). Le query funzionano (gli altri 20 controlli passano). | — | **Aperto**: capire perché `grey` nel container. Confronto possibile: `curl 127.0.0.1:6333/collections/wikipedia_films_it_v3` vs binario locale. |
| 2026-12-04 | 9 · backend nel container | fatto (verificato) | Healthcheck `healthy` su `:8010`. Controllo RAG eseguito DENTRO il container contro `qdrant:6333` tramite un wrapper che sostituisce la variabile `URL` (lo script ha `127.0.0.1` scritto nel codice; non modificato): 20/22 come sull'host, i due falliti sono lo stato `grey`. Nessuna modifica alla logica applicativa. Nessuna chiamata a modelli. | — | — |
| 2026-12-04 | 10 · frontend (docs + mappa) | fatto, commit `f107fca` (repo marco-m-netflix) | (a) `mappa.html` del frontend RICOSTRUITA dal template della skill `project-map-3-tabs` (`myLink3/skills/project-map-3-tabs/map.template.html`): 3 tab `graph`/`code`/`links`, palette della skill. Scostamenti dal template, documentati: `url()` accetta URL diversi per modalità; blocco «Comandi da copiare» con pulsante Copia (il template non ne ha); 3 righe CSS solo di spaziatura. Il contenuto precedente (2 tab, palette rossa) è in git. (b) README: variabili con momento di lettura (build time), avvio locale (`nvm use`, `npm run serve`), Docker standalone e con lo stack, nota su Node 16 in `netlify.toml` e `deploy.yml`. (c) AGENTS.md: comandi Docker, nota sul build time. Verifiche: `node --check` dello script; 0 collegamenti non risolti (script di controllo); screenshot headless delle 3 tab in Chrome; `docker build` standalone e `docker run` su 8092 (200, URL backend nel bundle). | `mappa.html`, `README.md`, `AGENTS.md` | Verificare il `docker compose` completo al passo 12. |
| 2026-12-04 | 11 · NetflixScout docs + mappa | fatto (commit: vedi `git log`) | Scelta: la tab «Avvio servizi» è stata RINOMINATA «Docker e avvio locale» e ampliata, invece di aggiungere una tab duplicata (aveva già i comandi locali). La mappa di NetflixScout NON segue la skill a 3 tab (è un albero esplorabile con pagine di avvio): non l'ho convertita, va decisa a parte. Aggiunti pulsanti Copia su ogni blocco di comandi (`addCopyButtons`). README e AGENTS aggiornati (tab rinominata, avvertenze). | `mappa.html`, `README.md`, `AGENTS.md` | — |
| 2026-12-04 | 12 · verifica end-to-end | fatto, parziale per scelta | Aggiunto `healthcheck` al servizio `frontend` (`wget` busybox su `/`), prima mancante. Stack: `docker compose ps` → qdrant healthy, backend healthy, frontend healthy. `/health` 8010 `{"status":"ok"}`; Qdrant `/collections` 200; CORS: `access-control-allow-origin: http://localhost:8080` su `/settings`; `POST /conversations` 201 e `GET`/`DELETE` 204, nessuna chiamata a modelli (`/messages` NON chiamato). Browser: screenshot headless di `http://localhost:8080/`, home caricata, 0 errori in console. Collezioni: `wikipedia_films_it_v3` 41138 punti, `wikipedia_series_it_v1` 101706 punti, entrambe ancora `grey` (problema aperto). NON eseguito: un messaggio di chat end-to-end (costerebbe chiamate OpenAI/TMDb: serve permesso). | `docker-compose.yml` | Chat reale: solo con permesso esplicito. |

