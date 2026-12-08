# Runbook NetflixScout — rilascio, chiave OpenAI, backend, rollback

Stato al 2026-12-06 (branch `release-prep`, nessun commit, CD spenta, nessuna release, produzione intatta).
Decisioni del proprietario: GHCR pubblico se sicuro; Qdrant resta; nessuna risorsa aggiunta prima di misurare; nessun deploy automatico senza approvazione esplicita.

## 1. Approvazione prima del deploy (da fare tu, su GitHub)

Il job `release` di `.github/workflows/cd-release.yml` dichiara `environment: production`. **GitHub blocca il job e aspetta l'approvazione solo se l'environment ha revisori obbligatori.** Un environment senza regole si crea da solo e non chiede nulla.

1. Repository `182Marco/NetflixScout` → Settings → Environments → New environment → `production`.
2. Required reviewers → aggiungi il tuo account. Lascia «Prevent self-review» come preferisci: con un solo revisore, quella regola impedirebbe di approvare le proprie release.
3. Deployment branches: limita a `main`.
4. Verifica (solo lettura): `curl -s https://api.github.com/repos/182Marco/NetflixScout/environments/production` deve mostrare `protection_rules` con `required_reviewers`. Oggi il repository non ha alcun environment.

**Prova da fare prima di `CD_ENABLED=true`**: una run di `workflow_dispatch` di `cd-release` deve fermarsi in stato «Waiting» e non costruire nulla finché non la approvi. Oggi la prova non è stata fatta: è un passo tuo.

## 2. GHCR privato (stato reale dal 2026-12-08)

- I pacchetti `netflixscout-backend`, `marco-m-netflix` e `netflixscout-release` sono **privati** (scelta approvata): l'accesso anonimo dà 401.
- Il server si autentica con un token classico con SOLO `read:packages`, inserito con `docker login ghcr.io -u 182Marco --password-stdin` (token via stdin, mai in argomenti o in chat). Il file `/root/.docker/config.json` è 600 e la directory `/root/.docker` è 700.
- Rinnovo del token: prima della scadenza, creare un nuovo token `read:packages`, rifare il login, revocare il vecchio.
- Controllo immagini (lettura): `docker pull ghcr.io/182marco/netflixscout-release:prod` deve riuscire sul server.
- Controllo contenuto immagine backend: `docker run --rm --entrypoint sh <immagine> -c 'find /app -maxdepth 2 -name ".*"'` deve elencare solo file di configurazione non segreti (`.env.example`, `.gitignore`, `.dockerignore`, `.gitleaks.toml`).

## 3. Chiave OpenAI (da fare tu, la chiave la inserisci tu)

Lo script `scripts/rotate_openai_key.sh` legge la chiave da un prompt nascosto, non la stampa, non la mette nella history della shell né nella riga di comando, controlla che abbia la forma `sk-…`, fa un backup privato del file precedente e sostituisce la riga in modo atomico.

Sul server (una volta sola, copia dal repository di controllo, non dal repository pubblico):

```
ssh root@<IP-del-server>
mkdir -p /root/ns-ops && chmod 700 /root/ns-ops
# dal tuo Mac, in un altro terminale: copia i due script (nessun segreto nei file)
scp scripts/rotate_openai_key.sh scripts/recreate_backend.sh root@<IP-del-server>:/root/ns-ops/
# sul server
chmod 700 /root/ns-ops/*.sh
/root/ns-ops/rotate_openai_key.sh      # digita la chiave al prompt nascosto, poi Invio
```

Lo script non riavvia nulla. Il backup contiene la chiave **vecchia**: cancellalo quando la chat risponde (`rm /srv/netflixscout/.env.bak-*`).

Verifica senza leggere il file: `grep -c '^OPENAI_API_KEY=' /srv/netflixscout/.env` deve dare `1`; `stat -c '%a' /srv/netflixscout/.env` deve dare `600`.

## 4. Ricreare solo il backend (senza Qdrant)

`scripts/recreate_backend.sh` esegue `docker compose up -d --no-deps --force-recreate backend`: ricrea solo il backend. Non nomina Qdrant, l'edge o i volumi, non fa `down`, non rimuove immagini. Aspetta lo stato `healthy`.

```
# sul server, dopo la chiave
BACKEND_IMAGE=netflixscout-backend:tmdb-proxy-fcdf778 /root/ns-ops/recreate_backend.sh
```

Prima di ogni esecuzione: `docker ps --format '{{.Names}} {{.Status}}'` (Qdrant deve essere `healthy` prima e dopo). Il comando è stato provato con un Docker finto nei test (`tests/test_release_prep.py`), **non** sul server. Il primo uso reale va visto insieme.

## 5. Stato di rollback (aggiornato 2026-12-08)

- Stato registrato: `/srv/netflixscout/state/current.env` contiene il deploy sano `sha-0e3083ed5e74` (digest backend e frontend). Il deploy precedente è stato sostituito da questo; resta la **baseline** manuale `netflixscout-backend:tmdb-proxy-fcdf778` (immagine locale, non rimossa).
- Rollback automatico: se la nuova release non passa l'health check, `deploy_remote.sh` riavvia i digest registrati in `current.env` precedenti (`state/current.env` viene riscritto solo dopo un deploy sano). Non eseguito con un deploy fallito reale: è verificato offline (`tests/test_deploy_script.py`).
- Test reale NON eseguito: forzare un rollback richiede di riavviare il backend in produzione due volte. Da fare in una finestra con operatore presente, con un digest GHCR inesistente (il pull fallisce prima di qualunque modifica al compose e attiva il ramo di ripristino).
- Rollback manuale sempre possibile: `DOMAIN=37-27-199-103.sslip.io /srv/netflixscout/app/scripts/deploy_remote.sh --digests <backend@sha256> <frontend@sha256> <etichetta>` con i digest precedenti, oppure `netflixscout-backend:tmdb-proxy-fcdf778` (§4).
- Il frontend è ora un servizio del compose (`netflixscout-frontend-1`): un rollback completo richiede i digest di entrambe le immagini.

## 6. Cosa NON fare

- Non impostare `CD_ENABLED=true` prima dei punti 1 e 2 (approvazione e GHCR) e di un tuo via libera scritto.
- Non eseguire `docker compose down`, `down -v`, `docker volume rm` o `docker image prune`.
- Non stampare `.env`, `.env.bak-*` o l'output di `docker inspect` sui campi di ambiente.
- Non modificare Qdrant (`netflixscout-qdrant-1`): nessun comando di questo runbook lo riavvia.
