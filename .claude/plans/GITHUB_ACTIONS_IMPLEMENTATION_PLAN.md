# Piano CI/CD con GitHub Actions per NetflixScout

> Questo è il contenuto che, dopo l'approvazione, verrà scritto in `.claude/plans/GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md` (step 0). In plan mode posso scrivere solo questo file.

## Context
Né NetflixScout né `marco-m-netflix` hanno workflow. Si vuole una CI gratuita e senza segreti (test, Docker, lint, sicurezza) subito, e una CD provider-agnostica da attivare alla pubblicazione. Vincoli: nessuna chiamata a servizi a pagamento, nessun embedding, nessuna ricostruzione dei dati, dati Qdrant/SQLite persistenti fuori dalle immagini, nessun segreto pubblicato, nessuna modifica applicativa non necessaria.

## 1. Stato attuale verificato

### Backend `182Marco/NetflixScout` (branch `main`, 798 file tracciati, commit minuscoli senza prefisso)
- Nessun `.github/`. Python 3.11, `requirements.txt` pinnato, nessun file dev (pytest installato a mano). Nessun `pyproject`/`pytest.ini`; `tests/conftest.py` registra solo i marker `integration` e `qdrant_server` (nessun test li usa: gli skip sono `skipif`/`pytest.skip`).
- ~1.880 test in `tests/` (+ `pipelines/*/tests`), offline per costruzione. Gli skip scattano da soli se mancano: DB `cinema_db/data/*.sqlite3`, Qdrant su 6333, `node`, `../marco-m-netflix`.
- **Unico fallimento atteso in clone pulito (da confermare con una prima esecuzione)**: `tests/test_start_qdrant_script.py::test_it_listens_only_on_localhost_on_the_real_storage_and_outside_the_repository` (richiede `dbVettoriale/qdrant_openai/storage`, gitignorato, senza skip).
- Lint/format/static analysis Python: **nessuno** (nessun ruff/flake8/black/mypy/pre-commit/editorconfig).
- Docker: `Dockerfile` (python:3.11-slim, `constraints.docker.txt`, utente 10001, uvicorn 1 worker, healthcheck `/ready`); `docker-compose.yml` con `qdrant` (v1.20.0, volume `qdrant_storage`, `/readyz`), `backend` (`.env`, bind-mount read-only del SQLite, porta 8010), `frontend` (build context `../marco-m-netflix`, porta 8080). `.dockerignore` esclude già dati, `.env`, tests, pipelines.
- Endpoint: `/health` (liveness), `/ready` (503 se mancano dipendenze).
- `.env.example` esiste; `app.py` tollera `.env` assente.

### Frontend `182Marco/marco-m-netflix` (branch `main`)
- Nessun `.github/`. Vue 3 + Vue CLI 5 (webpack), `package-lock.json`, `.nvmrc` = 22, Dockerfile `node:22-alpine` → `nginx:1.27-alpine` (nessun HEALTHCHECK, nessun `/healthz`).
- **Nessun test.** Verifica = `npm run lint` + `npm run build`. ESLint 8 (`.eslintrc.js`), Prettier 2.8 (`format:check`).
- `npm run lint` richiede Node 22 (con Node 16 fallisce per il parser: non è un difetto del codice). `format:check` oggi **fallisce su 7 file** (`AGENTS.md`, `mappa.html`, `README.md`, 4 scss).
- `VUE_APP_*` sono incorporate nel bundle a build time (la chiave TMDb è quindi pubblica nel build distribuito).
- `dist/` è committata e `npm run build` la riscrive. Residui obsoleti: `deploy.yml` (fuori da `.github`, Node 16, mai eseguito), `netlify.toml` Node 16, `deploy.sh`.
- Dipendenze anomale in `dependencies` (`@vue/cli`, `npm`, `run`, `serve`): da non toccare, ma da tenere presenti per `npm audit`.

### Mappa e stile
- `mappa.html` (407 KB): 4 tab fissi in `TABS` (riga ~2300: grafico, file e cartelle, link di avvio, comandi); `renderLinks()`/`renderCommands()`; pulsante «Copia» automatico su ogni `pre.cmd` (`addCopyButtons`, ~2274). `TREE` a mano, `BANDS/NODES/EDGES` per il grafico.
- **Non esiste nessuna skill "estetica"** in `.claude/skills` né in `~/.claude/skills` (solo `new-netflixscout-tool` e `frontend-standards`). Lo stile da rispettare è quello inline di `mappa.html`: la nuova sezione riusa le sue classi (`cmdbox`, `pre.cmd`, card, `renderCommands`) senza CSS nuovo.

## 2. Architettura proposta

Principi: workflow piccoli e indipendenti, `concurrency` con `cancel-in-progress` per ref, `paths-ignore` per le sole modifiche di docs, `permissions: contents: read`, nessun segreto nella CI, azioni fissate a major/SHA, cache pip/npm via `setup-python`/`setup-node`.

Trigger comune CI: `push` su `main` + `pull_request` verso `main` (nessuna doppia esecuzione: i push sui branch di PR non partono, perché il trigger `push` è limitato a `main`).

### Backend (`.github/workflows/`)
| File | Trigger | Contenuto |
|---|---|---|
| `ci-tests.yml` | push main, PR | Python 3.11, `pip install -r requirements.txt pytest`, `python -m pytest -q -m "not integration and not qdrant_server" -p no:cacheprovider` + `pipelines/wikipedia_series/tests`. Node 22 per i test che usano `node`. Env: `OPENAI_API_KEY=ci-dummy` solo se un test lo richiede (nessun segreto reale). Rete bloccata a livello logico: i test sono già offline; passo di controllo opzionale che fallisce se compaiono chiamate a host esterni (step 1b). |
| `ci-lint.yml` | push main, PR | Ruff (solo regole di errore reale `E9,F63,F7,F82,F401` all'inizio) + `ruff format --check` **non bloccante** in un primo momento. Vedi decisione D3. |
| `ci-docker.yml` | push main, PR (paths: `Dockerfile`, `docker-compose.yml`, `constraints.docker.txt`, `requirements*.txt`, `.dockerignore`, workflow) | `docker compose config -q` (con `.env` da `.env.example` e frontend fuori), `docker build` backend con buildx + cache GHA, avvio del container backend senza dati e verifica `/health`; checkout del frontend (`actions/checkout` con `repository: 182Marco/marco-m-netflix`, `path: ../marco-m-netflix` non consentito → checkout in `$GITHUB_WORKSPACE/marco-m-netflix` e `--build-arg`/override del context) per validare `compose config` e build del frontend. |
| `ci-security.yml` | push main, PR, `schedule` settimanale | `pip-audit -r requirements.txt` (+ `-r requirements-pipelines.txt`), `gitleaks` (storia completa, solo rilevamento), Trivy sulle immagini costruite (`HIGH,CRITICAL`, solo report in avvio). Dependabot (`.github/dependabot.yml`: pip, github-actions, docker; settimanale, limite PR). |

### Frontend (repo `marco-m-netflix`)
| File | Trigger | Contenuto |
|---|---|---|
| `ci.yml` | push main, PR | Node 22, `npm ci`, `npm run lint`, `npm run format:check`, `npm run build` (con `VUE_APP_*` vuote/di default; `git status --porcelain dist` ignorato perché `dist/` committata viene riscritta: controllo che il build riesca, non che `dist` coincida). |
| `docker.yml` | push main, PR (paths Dockerfile, nginx.conf, package*.json) | `docker build` con build-arg segnaposto, run del container e `curl -f /`. |
| `security.yml` | push main, PR, schedule settimanale | `npm audit --omit=dev --audit-level=high` (report, bloccante solo sulle `dependencies` effettive di runtime: le dipendenze anomale producono rumore, vedi D5) + Dependabot npm/actions. |

### CD (predisposta, **disattivata**; step 9–13)
Workflow `cd-release.yml` nel backend, innescato da `workflow_run` (CI verde su `main`) o da tag `v*`, e `workflow_dispatch` manuale. Tutto governato da *repository variables* così da funzionare con qualunque provider:
1. **Build+push** immagini (backend e frontend) con buildx su registry configurabile (`REGISTRY`, default `ghcr.io/182marco`; login via `REGISTRY_USER`/`REGISTRY_TOKEN` o `GITHUB_TOKEN` per GHCR). Tag immutabili `sha-<short>` + `latest`/`vX.Y.Z`. Il frontend riceve i `VUE_APP_*` come variabili (non segreti: sono pubbliche nel bundle).
2. **Deploy** via SSH (`DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_PATH`) che esegue sul server `docker compose -f docker-compose.prod.yml pull && up -d` con `IMAGE_TAG=<sha>`. Nessun volume viene mai ricreato o rimosso (mai `down -v`); Qdrant e SQLite sono volume/bind-mount esterni al compose di deploy e popolati una volta con `docs/REBUILD.md`/`backup_qdrant_storage.py`. `.env` vive solo sul server.
3. **Approvazione manuale**: job di deploy legato a un *Environment* `production` con *required reviewers* (attivabile dalle impostazioni, senza codice).
4. **Healthcheck post-deploy**: polling di `https://$PUBLIC_URL/ready` (backend) e `/` (frontend), N tentativi con timeout.
5. **Rollback**: il server tiene `previous_tag` in un file; se l'healthcheck fallisce lo script rimette il tag precedente e rifà `up -d`; il job fallisce comunque. Rollback manuale: `workflow_dispatch` con input `image_tag`.
6. Nuovo file `docker-compose.prod.yml` (immagini da registry, `image:` invece di `build:`, volumi esterni nominati `external: true`) più `scripts/deploy_remote.sh`. Nessuna modifica a `docker-compose.yml` di sviluppo.

Il deploy è l'**unico** punto che richiederà segreti; la CI ordinaria no.

## 3. Differenza CI (subito) vs CD (futura)
CI: solo lettura, nessun segreto, nessun servizio esterno, esito = merge consentito o no. CD: scrive su un registry, usa segreti SSH/registry, richiede un server, un Environment protetto e dati già presenti sul server; resta spenta (workflow con `if: vars.CD_ENABLED == 'true'`, solo `workflow_dispatch`) finché non si pubblica.

## 4. Sequenza degli step (un commit ciascuno)

Registro: `.claude/plans/GITHUB_ACTIONS_PROGRESS.md`, con per ogni step: stato, data, esito, divergenze, file modificati, **punto di ripresa**.

0. **Documenti**: copiare questo piano in `.claude/plans/GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md` e creare il registro. Accettazione: file presenti, nessun altro cambiamento.
1. **Baseline locale (nessun commit)**: in un clone pulito temporaneo lanciare il comando di `ci-tests.yml`; registrare i test che falliscono/skippano e il tempo. Accettazione: elenco dei fallimenti noto prima di scrivere il workflow.
1b. **Sistemare il fallimento atteso** con un `skipif` sulla cartella dati mancante nel solo test (modifica ai test, non all'app) oppure `--deselect` nel workflow (D2).
2. **`ci-tests.yml` backend**. Accettazione: verde su una PR di prova; tempo < ~10 min; nessun segreto referenziato (`grep secrets` vuoto).
3. **`ci-lint.yml` backend** + configurazione ruff minima (D3). Accettazione: verde senza riformattare il repo.
4. **Frontend `ci.yml`** dopo aver deciso D4 (formattare i 7 file o escluderli da Prettier, commit separato). Accettazione: lint+format+build verdi su Node 22.
5. **`ci-docker.yml` backend** (compose config + build backend + `/health`). Accettazione: build con cache < 5 min la seconda volta; compose valido.
6. **Frontend `docker.yml`** + build del frontend nel workflow backend (checkout dei due repo). Accettazione: immagine nginx risponde 200 su `/`.
7. **Sicurezza backend**: `ci-security.yml` + `dependabot.yml`. Accettazione: report prodotto; eventuali CVE trovati elencati nel registro, non corretti nello stesso commit.
8. **Sicurezza frontend**: `security.yml` + `dependabot.yml`. Accettazione: come sopra.
8b. **Branch protection** su `main` (impostazione GitHub manuale): required checks = i job sopra.
9. **Documentazione** (README di entrambi i repo, AGENTS.md pertinente, `mappa.html`). La sezione CI/CD della mappa va come **quinto tab** «CI/CD» (stesso schema di `TABS`/`render*`, comandi in `pre.cmd` con «Copia», card e classi esistenti; aggiornare `TREE` per `.github/`). Accettazione: test della mappa (`tests/test_cinema_schema_map.py`) verdi, nessun CSS nuovo.
   — Fine della fase CI. —
10. **CD: `docker-compose.prod.yml` + `scripts/deploy_remote.sh`** (rollback incluso), testati in locale con Docker. Accettazione: `docker compose -f docker-compose.prod.yml config` valido; i volumi sono `external`.
11. **CD: build+push registry** (`cd-release.yml`, parte 1, solo `workflow_dispatch`). Accettazione: immagini su GHCR con tag `sha-…`.
12. **CD: deploy SSH + healthcheck + rollback + Environment `production`**. Accettazione: prova su una VM/host di test con rollback forzato (healthcheck rotto di proposito).
13. **CD: attivazione** (`CD_ENABLED`, trigger `workflow_run`/tag) e aggiornamento documentazione. Solo quando si pubblica.

## 5. Costi e limiti GitHub Actions
- Repository **pubblici**: minuti gratuiti illimitati sui runner standard. **Privati** (piano Free): 2.000 min/mese Linux (macOS ×10). Stima per PR: tests ~8 min + lint ~1 + docker ~4 + security ~3 ≈ 16 min backend, ~6 min frontend. A ~100 esecuzioni/mese ≈ 1.600–2.200 min: al limite se il repo è privato → `paths-ignore`, `concurrency`, schedule solo settimanali.
- Cache Actions: 10 GB per repo; GHCR gratuito per immagini pubbliche, quota per le private.
- Nessun costo OpenAI/TMDb/YouTube in CI: nessuna chiave.

## 6. Rischi
- Il repo frontend, se privato, richiede un token (`FRONTEND_REPO_TOKEN`, PAT in sola lettura) per il checkout dal workflow backend; se pubblico, nessun segreto.
- La suite non è mai stata eseguita in clone pulito: possono emergere altri fallimenti oltre a quello noto.
- Test che usano `node`/`../marco-m-netflix` (`test_cinema_frontend_render.py`): in CI saltano, o richiedono checkout affiancato (D6).
- `dist/` committata: un build in CI la modifica; mai committare da CI.
- `VUE_APP_TMDB_API_KEY` incorporata nel bundle: pubblica per natura; non metterla tra i segreti «veri».
- Primo deploy: dati Qdrant/SQLite devono esistere sul server prima (rigenerarli costa ~8 USD di embedding, mai dentro la CD).
- `npm audit` sulle dipendenze anomale (`@vue/cli`, `npm`, `serve`) darà rumore.

## 7. Decisioni da approvare
- D1 Registry: GHCR (consigliato, zero configurazione) vs altro.
- D2 Test fallito in clone pulito: `skipif` nel test (consigliato) vs `--deselect`.
- D3 Python lint: nessuno strumento esiste; AGENTS.md vieta nuova config senza chiedere. Proposta: **ruff** con `ruff.toml` minimo (solo errori reali), format non bloccante.
- D4 Prettier del frontend: formattare i 7 file (consigliato per i 4 scss; ignorare i 3 documenti) vs ignorarli tutti.
- D5 `npm audit`: soglia `high`, solo report all'inizio.
- D6 Repository visibility (pubblico/privato) e quindi token per il checkout incrociato.
- D7 Stile della mappa: nessuna skill estetica esiste; confermo di replicare lo stile inline esistente di `mappa.html`.
- D8 Provider di deploy: SSH generico (consigliato) con Compose sul server.

## 8. Verifica del piano
Ogni step ha la propria accettazione sopra. Dopo lo step 9: una PR di prova su ciascun repo deve produrre solo check verdi, nessun segreto usato, e `git status` pulito dopo i workflow.

## 9. Primo step
Step 0 (documenti), poi step 1 (baseline in clone pulito), che sblocca D2.

## 10. Pubblicazione su Oracle Always Free (aggiunta il 2026-12-05)

Obiettivo: il backend, Qdrant e il frontend girano su una VM Oracle Always Free (Ampere ARM, Ubuntu 24.04, 2 OCPU, 12 GB RAM, circa 50 GB di disco), esposti in HTTPS su un dominio. GitHub Actions costruisce le immagini per ARM, le pubblica su GHCR e fa il deploy via SSH, con healthcheck e rollback sulla VM. La CD resta spenta (`CD_ENABLED`) fino al primo deploy manuale riuscito.

Scelte fissate in questa fase (riconsiderabili):
- **Un'unica VM** per Qdrant, backend, frontend e Caddy (certificati HTTPS automatici). Il frontend è servito dalla stessa VM: un solo dominio, `/api/*` va al backend con il prefisso tolto, il resto al frontend. Stessa origine: niente CORS in produzione.
- **Immagini solo ARM** (`linux/arm64`), costruite su runner `ubuntu-24.04-arm` (il repo è pubblico, quindi gratis). Il frontend è compilato nel workflow del backend, con checkout pubblico di `marco-m-netflix`: nessun token.
- **Dati fuori dalle immagini e fuori dal ciclo di deploy**: `/srv/netflixscout/qdrant_storage`, `/srv/netflixscout/data/cinema.v4.candidate6.sqlite3`, `/srv/netflixscout/.env`. Il deploy usa solo `up -d`; non fa mai `down` né rimuove volumi (testato con uno stub di `docker`).
- **Tag unico** `sha-<12 caratteri>` per backend e frontend: il commit testato da `ci-tests`.
- **Rollback**: il deploy scrive lo stato dell'ultimo deploy riuscito in `state/current.env`; se il nuovo tag non risponde entro il tempo previsto, torna a quello.
- **Segreti**: `.env` e la chiave SSH di deploy solo sulla VM e nell'environment `production` di GitHub. Le variabili `VUE_APP_*` sono pubbliche (finiscono nel bundle), quindi sono variabili, non segreti.

### Stato dei passi

Legenda proprietario: **AGENTE** (lo faccio io nel repo o via SSH), **UTENTE** (azione che solo tu puoi fare: account, pagamenti, DNS, segreti, decisioni).

| Passo | Proprietario | Stato | Note |
|---|---|---|---|
| A1 Artefatti di produzione | AGENTE | FATTO | `docker-compose.prod.yml`, `deploy/Caddyfile`, `scripts/deploy_remote.sh`, `scripts/oracle_bootstrap.sh` |
| A2 Test offline del deploy e del compose | AGENTE | FATTO | `tests/test_deploy_script.py` (7), `tests/test_prod_compose.py` (6). Rollback provato rompendo lo script: il test fallisce, poi passa |
| A3 Validazioni tecniche | AGENTE | FATTO | `docker compose config` con Docker reale, `caddy validate`, `actionlint` (exit 0 su tutti i workflow), `ruff` 0.17.6 |
| A4 Workflow CD (spento) | AGENTE | FATTO | `.github/workflows/cd-release.yml`, attivo solo con `CD_ENABLED=true` |
| O0 Account Oracle Cloud Free Tier | UTENTE | DA FARE | Serve una carta per la verifica. Scegli la home region con capacità Ampere (Milano o Francoforte) |
| O1 Creare la VM | UTENTE | DA FARE | Compute → Create instance: shape `VM.Standard.A1.Flex` (2 OCPU, 12 GB), Ubuntu 24.04 aarch64, boot 50 GB, IP pubblica. Serve la **chiave SSH pubblica** (la generiamo insieme: la privata resta sul tuo Mac) |
| O2 Regole di rete Oracle | UTENTE | DA FARE | Security List: TCP 22 solo dal tuo IP, TCP 80 e 443 da qualunque indirizzo |
| O3 Dominio | UTENTE | DA FARE | Un record A verso l'IP della VM (dominio proprio o DuckDNS). Mi serve il nome |
| O4 Preparazione della VM | AGENTE | IN ATTESA DI O1–O3 | Via SSH: `sudo bash scripts/oracle_bootstrap.sh` (Docker, swap, porte 80/443 nel firewall del sistema, cartelle) |
| O5 Accesso alle immagini su GHCR | UTENTE | DA DECIDERE | Consiglio: rendere i pacchetti `netflixscout-backend` e `marco-m-netflix` pubblici (nessun segreto nelle immagini). Alternativa: un token di sola lettura sulla VM |
| O6 Copia dei dati sulla VM | UTENTE + AGENTE | DA FARE | `.env`, database da 1,07 GB, storage Qdrant da 3,4 GB, con checksum. **Da chiarire**: qual è la copia autorevole dello storage Qdrant (il Qdrant che usi in locale è un tunnel SSH verso un altro host), perché va copiato con Qdrant fermo |
| O7 Primo deploy manuale | AGENTE | DA FARE | `DOMAIN=… scripts/deploy_remote.sh <tag>` sulla VM; verifica di `https://DOMAIN/` e `https://DOMAIN/api/ready` |
| C1 Variabili di repository | UTENTE | DA FARE | `DOMAIN`, `DEPLOY_HOST`, `DEPLOY_USER`, `VUE_APP_TMDB_BASE_URL`, `VUE_APP_TMDB_API_KEY`. `CD_ENABLED` resta `false` fino a O7 |
| C2 Environment `production` | UTENTE | DA FARE | Segreti `DEPLOY_SSH_KEY` (una chiave dedicata al deploy, non la tua personale) e `DEPLOY_KNOWN_HOSTS` (verificare l'impronta del server prima di salvarla). Revisori richiesti: tu |
| C3 Prima esecuzione della CD | AGENTE | DA FARE | Dopo O7 e C1–C2: `workflow_dispatch` con `CD_ENABLED=true`; poi il deploy automatico dopo ogni `ci-tests` verde su `main` |
| C4 Prova del rollback | AGENTE | DA FARE | Un deploy con tag che non risponde: lo script deve tornare all'ultimo tag sano e il job deve fallire |
| D1 Documentazione | AGENTE | DA FARE | README (sezione pubblicazione), tab CI/CD di `mappa.html` (deploy e rollback), riga in `AGENTS.md` |

### Rischi specifici di questa fase

- **ARM**: un pacchetto Python senza wheel per `aarch64` farebbe fallire la build (come è successo con numpy su Python 3.15). La prima build su runner ARM è la prova.
- **Oracle e le porte**: le immagini Ubuntu di Oracle bloccano le porte nel firewall del sistema, oltre che nella Security List. Lo script di preparazione le apre entrambe.
- **Capacità**: la VM Ampere può non essere disponibile nella regione scelta; in quel caso si riprova o si cambia regione (con l'account già creato non si cambia home region).
- **Memoria**: non ho misurato la RAM di Qdrant con queste collezioni. Lo swap da 4 GB è una rete di sicurezza, non una stima.
- **Un solo worker e cronologia in memoria**: il backend non va replicato. Ogni deploy che cambia l'immagine ricrea il container, e le conversazioni in corso si perdono (accettato per un progetto demo).
