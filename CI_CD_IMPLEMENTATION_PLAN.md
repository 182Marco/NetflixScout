# NetflixScout — piano CI/CD (pull-based)

Stato operativo e checkpoint: `CI_CD_PROGRESS.md`. Dettaglio del deploy sul server: `deploy/RUNBOOK.md`, `deploy/host/INSTALL.md`.

## Architettura scelta

```
git push origin main
  → ci-tests / ci-lint / ci-security / ci-docker          (GitHub Actions, nessun segreto, nessun servizio a pagamento)
  → cd-release (solo se CD_ENABLED=true, solo dopo ci-tests verde, fermo sull'approvazione dell'environment `production`)
      1. build backend e frontend (linux/amd64) → GHCR, tag sha-<commit>, digest riportati
      2. release/release.json (commit, digest) validato con scripts/release_manifest.py
      3. ghcr.io/182marco/netflixscout-release:prod (+ :sha-<commit>), FROM scratch, con manifest e bundle di deploy
  → server Hetzner (netflixscout-release.timer → scripts/pull_release.sh)
      - legge :prod con credenziali GHCR di sola lettura (file con permessi restrittivi, non negli argomenti)
      - se il digest è già installato: nessuna azione (idempotente)
      - aggiorna SOLO backend e frontend interessati; mai Qdrant; mai `down -v`; mai `.env` sovrascritto
      - health check; se fallisce torna all'ultima release sana (stato in /srv/netflixscout/state)
```

Il server non è raggiunto dalla CI: nessuna chiave SSH nei workflow. Il frontend resta su GitHub Pages (non viene spostato su Hetzner).

## Decisioni

- **Pull, non push**: la CI non apre connessioni verso il server. Il server decide quando aggiornarsi leggendo la release.
- **Approvazione umana** prima di ogni pubblicazione: environment `production` con revisore `182Marco`.
- **Digest, non tag mutabili**, nel manifest; `:prod` è solo il puntatore alla release corrente.
- **DOMAIN** come variabile di repository (`37-27-199-103.sslip.io`, pubblica): il job fallisce prima di costruire se è vuota o malformata.
- **Rollback**: ultima release sana nello stato locale + immagini precedenti conservate (`rollback-bench-1439e3a` come ultimo riferimento manuale noto).

## Fasi

| Fase | Contenuto | Stato |
|---|---|---|
| A | Ricognizione di workflow, script, server, GitHub | fatta (2026-12-08) |
| B | Piano (questo file) | fatta |
| C | Workflow CI/CD, script di pull, unit systemd, runbook | nel repo (PR #8 mergiata) |
| D | Test: offline, CI, build GHCR, pull sul server, rollback, dati intatti | parziale: vedi PROGRESS |
| E | Attivazione: CD_ENABLED, approvazione, prima release reale, installazione timer | bloccata su SSH e approvazione |
| F | Verifica finale con evidenze | non iniziata |

## Limiti noti

- La porta 22 del server è filtrata dalla rete da cui lavoro; senza SSH non si installano timer, credenziali GHCR né si verifica il deploy.
- La chiave OpenAI è già stata ruotata sul server (non modificata in questo lavoro).
- Northflank resta fallback (non toccato).
