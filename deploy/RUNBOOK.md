# Runbook NetflixScout — rilascio, verifiche, rollback

Stato al 2026-12-08, dopo la release `7b574ae` distribuita sul server Hetzner. Fonte di verità per lo stato: GitHub
(run e variabili) e il server (`state/current.env`, `docker ps`, journal del timer). Per la CI/CD di Foodsy vedi il
repository `deliveBoo`, `CI_CD_PROGRESS.md`.

## 1. Stato verificato

| Voce | Valore | Verificato come |
|---|---|---|
| Branch di default | `main` a `7b574ae` (merge PR #10 con la guardia del dispatch) | GitHub |
| CI su `main` | `ci-tests`, `ci-lint`, `ci-security`, `ci-docker`: `success` su `7b574ae` | run GitHub |
| `CD_ENABLED` | **`true`** (repository): deploy automatici a ogni CI verde su `main`, con approvazione manuale | `gh variable get` |
| Environment `production` | revisore `182Marco`, policy dei branch presente | GitHub API |
| Release `7b574ae` | run `48104187974` (automatico da `main`), approvata, `success` | GitHub |
| Manifest installato | `commit 7b574ae…`, backend `sha256:e399fb1a…`, frontend `sha256:661ce231…` | bundle GHCR letto e confrontato |
| Container in esecuzione | backend e frontend sui digest di `7b574ae`; Qdrant invariato (`StartedAt` 2026-12-06) | `docker inspect` |
| Timer | `netflixscout-release.timer` abilitato e attivo, ogni 5 minuti | `systemctl` |
| Idempotenza | seconda esecuzione: `up to date: 7b574ae… is running`, nessun riavvio | journal |

Ultima versione sana precedente: `sha-0e3083ed5e74` (backend `bb54fffd…`, frontend `6f418363…`). Il deploy del
`7b574ae` ha ricreato backend e frontend; il codice è cambiato solo nel workflow e nei test (nessun cambio applicativo
tra `0e3083e` e `7b574ae`).

## 2. Come parte una release

- **Automatica:** ogni `ci-tests` completato con successo su `main` avvia `cd-release`. Il job `release` aspetta
  l'approvazione di `production`; dopo l'approvazione costruisce backend e frontend, pubblica il manifest e il bundle su GHCR.
- **Manuale:** Actions → `cd-release` → *Run workflow* → branch **`main`**. Un dispatch da un altro branch termina nel job
  `refuse-branch` (nessun environment, nessun permesso `packages`, nessun build e nessun push). Il job `release` verifica
  anche che `ci-tests` sia verde per lo SHA prima di costruire.
- **Approvazione:** solo l'environment `production` (revisore `182Marco`). Prima di approvare, controllare nella pagina del
  run lo SHA, che deve essere l'HEAD di `main`, e che `ci-tests` sia verde.
- Il server non riceve connessioni dalla CI: legge il manifest da GHCR (credenziali read-only sul server) e distribuisce i
  digest che il manifest nomina.

## 3. Verifiche dopo una release

Il server (`root`, SSH) esegue già il timer. Verifiche da fare dopo ogni rilascio approvato, senza modificare nulla:

1. Digest: `docker inspect -f '{{.Config.Image}}' netflixscout-backend-1 netflixscout-frontend-1` deve dare i digest del
   `release.json` nel bundle `ghcr.io/182marco/netflixscout-release:prod`.
2. Endpoint pubblici: `https://<dominio>/api/health` → `{"status":"ok"}`; `https://<dominio>/api/ready` → `ready` con
   `film_index` e `series_index` `green` e i conteggi attesi (41.138 e 101.706); la home del frontend → 200.
3. Qdrant (sola lettura, dalla rete Docker): `wikipedia_films_it_v3` e `wikipedia_series_it_v1` `green` con i conteggi
   sopra. Non ricreare Qdrant; non eseguire test RAG che consumano OpenAI.
4. Idempotenza: `systemctl start netflixscout-release.service` su una release già installata deve dire `up to date` e non
   riavviare nulla (`docker inspect` degli `StartedAt` invariati).
5. Timer: `systemctl is-active netflixscout-release.timer` → `active`; `systemctl list-timers netflixscout-release.timer`.

### GHCR privato (stato reale dal 2026-12-08)

- I pacchetti `netflixscout-backend`, `marco-m-netflix` e `netflixscout-release` sono **privati** (scelta approvata): l'accesso anonimo dà 401.
- Il server si autentica con un token classico con SOLO `read:packages`, inserito con `docker login ghcr.io -u 182Marco --password-stdin` (token via stdin, mai in argomenti o in chat). Il file `/root/.docker/config.json` è 600 e la directory `/root/.docker` è 700.
- Rinnovo del token: prima della scadenza, creare un nuovo token `read:packages`, rifare il login, revocare il vecchio.
- Controllo immagini (lettura): `docker pull ghcr.io/182marco/netflixscout-release:prod` deve riuscire sul server.
- Controllo contenuto immagine backend: `docker run --rm --entrypoint sh <immagine> -c 'find /app -maxdepth 2 -name ".*"'` deve elencare solo file di configurazione non segreti (`.env.example`, `.gitignore`, `.dockerignore`, `.gitleaks.toml`).

## 4. Rollback

- **Automatico:** lo script (`scripts/pull_release.sh` sul server, `scripts/deploy_remote.sh` nel bundle) torna all'ultimo
  deploy sano registrato in `/srv/netflixscout/state/current.env` se la nuova release non passa il controllo di salute.
- **Manuale, ad altra versione:** riattivare i digest precedenti con lo script di deploy in modalità digest (vedi
  `tests/test_deploy_script.py`: `test_digest_mode_rollback_restores_the_previous_digests_without_pulling`); i digest
  `sha-0e3083ed5e74` sono quelli in §1. Un rollback del frontend richiede sempre anche il digest del frontend.
- **Non** fare rollback forzati senza una necessità concreta: un rollback ricrea backend e frontend, Qdrant non si tocca.

## 5. Chiave OpenAI e backend

- La chiave sta solo in `/srv/netflixscout/.env` (600), mai nei log o nei report. Rotazione con
  `scripts/rotate_openai_key.sh` (prompt nascosto, backup privato, nessun riavvio). Dopo la rotazione ricreare solo il
  backend con `scripts/recreate_backend.sh` (`up -d --no-deps --force-recreate backend`); non toccare Qdrant.
- Verifica senza leggere il file: `grep -c '^OPENAI_API_KEY=' /srv/netflixscout/.env` → `1`;
  `stat -c '%a' /srv/netflixscout/.env` → `600`.
- **Non verificato in questa sessione:** lo stato della chiave OpenAI attuale e l'eliminazione dei backup `.env.bak-*`.
  Verificare a mano prima di chiudere.

## 6. Cosa NON fare

- Non disattivare `CD_ENABLED` dopo le release: il sistema è pensato per deploy a ogni push su `main` con approvazione.
- Non approvare un run se lo SHA non è l'HEAD di `main` o se `ci-tests` non è verde.
- Non eseguire `docker compose down`, `down -v`, `docker volume rm` o `docker image prune`.
- Non stampare `.env`, `.env.bak-*` o l'output di `docker inspect` sui campi di ambiente.
- Non modificare Qdrant (`netflixscout-qdrant-1`) né Northflank.

## 7. Servizi pubblici e persistenza (2026-12-08)

| Servizio | Dove | Verificato |
|---|---|---|
| Backend API | `https://37-27-199-103.sslip.io/api` (Caddy → `ns-backend:8000`, solo `/api/*`) | `/api/health` 200 `{"status":"ok"}` |
| Readiness | `https://37-27-199-103.sslip.io/api/ready` | `status` `ready`, `film_index` e `series_index` `green` (41.138 e 101.706 punti), `cinema_db` ok |
| Frontend (VM) | `https://37-27-199-103.sslip.io/` (Caddy → `ns-frontend:80`) | 200 |
| Frontend (Pages) | `https://182marco.github.io/marco-m-netflix/` (chiama il backend sull'URL sopra) | 200 |
| Qdrant | rete Docker interna, nessuna porta pubblica; storage `/srv/data/netflixscout/qdrant_storage` (Volume) | `green` nelle collezioni, §3 |
| Copia cinema | `/srv/data/netflixscout/cinema/cinema.v4.candidate6.sqlite3`, montata in sola lettura nel backend | `cinema_db` ok in `/api/ready` |
| Secret | `/srv/netflixscout/.env` (sistema, 600), mai sul Volume | §5 |

- **Caddy condiviso con Foodsy** (`deploy/edge/Caddyfile.shared`, progetto `edge`): il sito Foodsy è `https://foodsy.37-27-199-103.sslip.io`. Un restart o una ricreazione di `edge-caddy-1` tocca entrambi i siti; i deploy di NetflixScout non lo ricreano.
- **Pulizia Docker**: `docker image prune -f` è stato eseguito una volta il 2026-12-08 sul server (solo immagini senza tag e non usate, dopo il cutover Foodsy). Restano le immagini di rollback indicate in §4. Il divieto generico di §6 resta valido: nessun `prune` senza verificare prima i digest di rollback.
- **Backup**: il progetto in `deploy/host/BACKUP.md` non è ancora implementato. Sul server non risulta alcun timer o job di backup oltre ai due timer di release.

