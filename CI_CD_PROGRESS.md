# CI/CD — checkpoint NetflixScout

Data: 2026-12-08. Piano: `CI_CD_IMPLEMENTATION_PLAN.md`.

## Stato effettivo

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
