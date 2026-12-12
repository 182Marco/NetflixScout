# CI/CD — checkpoint NetflixScout

Data: 2026-12-08. Piano: `CI_CD_IMPLEMENTATION_PLAN.md`.

## Stato effettivo (storico, mattina del 2026-12-08)

Superato dalle sezioni «Aggiornamento» in fondo e da `deploy/RUNBOOK.md` §1, che è lo stato corrente.

- **CI su `main`**: verde sul commit `0e3083e` (ci-tests, ci-lint, ci-security, ci-docker).
- **PR #8** (`release-prep`, environment production, runbook, script di rotazione chiave): tutti i check verdi, **mergiata** su `main` (`0e3083e`).
- **Variabili GitHub**: `DOMAIN=37-27-199-103.sslip.io` impostata (non segreta, validata dalla stessa regex del workflow); `CD_ENABLED=true` **impostata** (vedi sotto).
- **Release in attesa**: run `48086100304` di `cd-release` sul commit `0e3083e`, stato `waiting` sull'environment `production`. È in attesa del revisore `182Marco`. Approvazione: pagina della run (`https://github.com/182Marco/NetflixScout/actions/runs/48086100304`) → «Review deployments» → `production` → Approve. Pubblica su GHCR: `netflixscout-backend:sha-0e3083e…`, `marco-m-netflix:sha-0e3083e…`, `netflixscout-release:prod` (+ `:sha-…`). Non tocca il server.
- **Server**: NON raggiunto. Porta 22 filtrata dalla rete di lavoro (IP di uscita 93.46.151.193, TCP timeout); la 443 risponde. Endpoint pubblici `https://37-27-199-103.sslip.io/api/health` 200 e frontend GitHub Pages 200 al momento del controllo.
- **Installato sul server**: non verificato (nessun accesso). Nel repo esistono già `scripts/pull_release.sh` e `deploy/host/netflixscout-release.{service,timer}`; da installare.

## Decisioni prese

- Deploy pull-based dal server (nessun SSH dalla CI), come da `deploy/RUNBOOK.md`.
- `CD_ENABLED` acceso per ottenere una release reale con approvazione; i prossimi push su `main` con CI verde metteranno in coda una nuova release che aspetta approvazione (una per commit).
- Il frontend resta su GitHub Pages.

## Test eseguiti

- CI su `main` (0e3083e): verde.
- Suite offline di release/deploy (`tests/test_release_prep.py`, `tests/test_deploy_script.py`): verde in CI sulla PR #8.
- Controllo della regex DOMAIN sul valore reale: ok.

## Configurazioni richieste

- GitHub, repository: `DOMAIN` (fatto), `CD_ENABLED=true` (fatto).
- GitHub, environment `production`: revisore `182Marco` (presente).
- Server (da fare, serve SSH): credenziali GHCR di sola lettura in un file con permessi 600 accanto a `.env` (mai in argomenti); installazione di `scripts/pull_release.sh` e del timer systemd; `/srv/netflixscout/deploy.env` con i parametri del pull.

## Problemi residui

1. Accesso SSH al server bloccato dalla rete di lavoro: serve che l'IP di uscita sia ammesso dal firewall Hetzner, oppure lavoro da una rete già ammessa.
2. Approvazione della release in attesa (vedi sopra).

## Prossima azione esatta

1. Approvare la run `48086100304` nell'environment `production` (vedi sopra).
2. Con SSH disponibile: `ssh root@37.27.199.103`, creare il file credenziali GHCR di sola lettura (token con solo `read:packages`, inserito da file con `umask 077`, mai in riga di comando), copiare `scripts/pull_release.sh` e le unit in `/etc/systemd/system`, `systemctl enable --now netflixscout-release.timer`, poi verificare `journalctl -u netflixscout-release` e lo stato dei container (`netflixscout-backend-1`, `netflixscout-qdrant-1` healthy).

## Aggiornamento 2026-12-08 (sessione server)

- **Release approvata e pubblicata**: run `48086100304` (`cd-release`) completata con successo sul commit `0e3083e`. GHCR: `netflixscout-release:prod` e `:sha-0e3083ed5e74`, `netflixscout-backend:sha-0e3083ed5e74`, `marco-m-netflix:sha-0e3083ed5e74`.
- **Pacchetti GHCR privati** (accesso anonimo 401, come da runbook): il server ha bisogno di un login con token `read:packages`.
- **Server verificato in sola lettura**: progetto Compose `netflixscout` con `docker-compose.prod.yml` identico a quello del repo; volumi dati su `/srv/data/netflixscout/` (Qdrant e cinema db) non cambiati dal deploy; `.env` contiene le chiavi (nomi verificati, valori mai letti), `.backend-only.env` solo i riferimenti immagine. Container attuali: `netflixscout-backend-1` su `netflixscout-backend:tmdb-proxy-fcdf778` (healthy), `netflixscout-qdrant-1` (healthy), edge Caddy e Foodsy invariati. Il servizio `frontend` del compose NON è in esecuzione (per questo `https://DOMAIN/` risponde 502 oggi).
- **Installato sul server (2026-12-08, nessun segreto)**: `/srv/netflixscout/bin/pull_release.sh` (755), `/srv/netflixscout/bin/release_manifest.py` (644), `/etc/systemd/system/netflixscout-release.{service,timer}`, `/etc/netflixscout/pull.env` (600, solo `DOMAIN`). Timer **disabilitato** (`systemctl is-enabled` = disabled) finché il login GHCR non è fatto.
- **Non ancora fatto**: login GHCR; primo deploy; rollback (non c'è ancora un target: `state/current.env` assente; la baseline precedente è l'immagine locale `netflixscout-backend:tmdb-proxy-fcdf778`, senza frontend).

### Passo che richiede il titolare (token)

1. GitHub → Settings → Developer settings → Personal access tokens → **Tokens (classic)** → Generate: scope **solo `read:packages`**, scadenza impostata (es. 90 giorni).
2. Sul Mac, nel Terminale (il token non compare in chat né negli argomenti):
   ```
   read -s -p "token GHCR: " GHCR_TOKEN; echo
   printf '%s' "$GHCR_TOKEN" | ssh -i ~/.ssh/netflixscout_hetzner_new root@37.27.199.103 'docker login ghcr.io -u 182Marco --password-stdin'
   unset GHCR_TOKEN
   ```
   Deve stampare `Login Succeeded`. Poi verificare i permessi di `/root/.docker/config.json` (600).

### Sequenza dopo il login (da fare)

1. `pull_release.sh` una prima volta a mano (non il timer): valida il manifest con il validatore del server, installa compose e `deploy_remote.sh`, avvia backend e frontend per digest, health check su `https://DOMAIN/api/ready` e `https://DOMAIN/`.
2. Verifiche: `docker ps`, `curl https://DOMAIN/api/health`, versione (`/srv/netflixscout/state/current.env`), Qdrant e Caddy con stesso ID/creazione di prima, una domanda RAG reale.
3. Rollback: con una baseline registrata dopo il primo deploy riuscito, un digest inesistente forza il ramo di rollback di `deploy_remote.sh` (pull fallito → ripristino dei digest precedenti) senza modificare codice.
4. Abilitare il timer: `systemctl enable --now netflixscout-release.timer`.

## PRIMO DEPLOY AUTOMATICO — esito (2026-12-08, 15:14 UTC)

- **Credenziali**: `/root/.docker` 700, `/root/.docker/config.json` 600, login `ghcr.io` presente (contenuto mai letto). Pull di `netflixscout-release:prod`, `netflixscout-backend:sha-0e3083ed5e74`, `marco-m-netflix:sha-0e3083ed5e74` riuscito.
- **Manifest**: commit `0e3083ed5e7419c315cbea685f19351effc2b72c`, digest backend `sha256:bb54fffd…`, frontend `sha256:6f418363…`; validato con `/srv/netflixscout/bin/release_manifest.py`. Compose nella release identico a quello in esecuzione.
- **Baseline per rollback** prima del deploy: `state/current.env` = `baseline-tmdb-proxy-fcdf778` (backend `netflixscout-backend:tmdb-proxy-fcdf778`, frontend digest della release: il frontend non girava prima). Sostituita dal deploy riuscito.
- **Deploy**: `systemctl start netflixscout-release.service` → `deploy ok: sha-0e3083ed5e74`. Backend ricreato (digest), frontend creato e avviato, **Qdrant NON ricreato** (`Running`, avviato il 2026-12-06 12:46), Caddy e Foodsy NON toccati (avviati 2026-12-07).
- **Stato dopo il deploy**: `netflixscout-backend-1` healthy, 0 riavvii, immagine `…@sha256:bb54fffd…`; `netflixscout-frontend-1` healthy; `netflixscout-qdrant-1` healthy; `edge-caddy-1` up; `foodsy-app-1` e `foodsy-db-1` healthy.
- **Endpoint pubblici**: `https://37-27-199-103.sslip.io/api/ready` 200 (film_index 41.138 punti verde, series_index 101.706 punti verde, cinema_db ok); `/api/health` 200; `https://37-27-199-103.sslip.io/` 200; Foodsy `/` 200.
- **Dati**: volume `/srv/data/netflixscout/qdrant_storage` 1,6 GB presente, `cinema/` presente; nessun volume o backup toccato.
- **Timer**: `netflixscout-release.timer` ABILITATO e attivo (OnBootSec 3 min, OnUnitActiveSec 5 min). Secondo controllo manuale: «up to date: 0e3083ed… is running», nessun riavvio. Prossima esecuzione: 15:20 UTC.
- **Non testato (costi/rischio)**: chat RAG con chiamate OpenAI (da autorizzare); rollback forzato (vedi runbook §5).
- **Rollback**: target ora = `sha-0e3083ed5e74` (registrato in `current.env`); baseline manuale `tmdb-proxy-fcdf778` ancora presente.
- **Problemi noti**: il runbook §2 diceva di rendere i pacchetti pubblici: sbagliato per la decisione in vigore (privati), corretto. Documentazione di `INSTALL.md` già coerente.
- **Prossimo passo**: autorizzare (o no) il test RAG con una domanda; poi test di rollback in finestra presidiata; poi la prima release successiva (un push su `main` con CI verde + approvazione) per verificare l'aggiornamento automatico reale.

## Aggiornamento 2026-12-08 (riallineamento con `main`, PR #9)

- **Stato corrente**: vale `deploy/RUNBOOK.md` §1. `CD_ENABLED=true` è definitivo; GHCR resta **privato** (token `read:packages` sul server, RUNBOOK §2 «GHCR privato»); timer `netflixscout-release.timer` attivo; rollback registrato in `/srv/netflixscout/state/current.env`.
- **Prima release** (`0e3083e`, run `48086100304`): completata con successo; backend e frontend healthy, Qdrant e volumi dati non toccati.
- **Release successiva** (da `main`, vedi RUNBOOK): `7b574ae` (PR #10, guardia del dispatch manuale solo da `main`), distribuita dal timer; il codice applicativo non è cambiato tra `0e3083e` e `7b574ae`. Idempotenza verificata («up to date», nessun riavvio).
- Le frasi «server non raggiunto», «timer disabilitato», «login GHCR non fatto» nelle sezioni precedenti sono storia, non stato.
