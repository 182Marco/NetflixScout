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

## 2. GHCR pubblico

Oggi `ghcr.io/182marco/netflixscout-backend`, `marco-m-netflix` e `netflixscout-release` non esistono ancora (il job non è mai girato); il 403 anonimo non distingue «privato» da «assente».

- Sicurezza: l'immagine backend contiene solo il codice dell'applicazione. `.env` è escluso dal contesto (`.dockerignore`), e dopo questa preparazione lo sono anche `.claude/`, `.github/` e `AGENTS.md` (piani interni, non segreti, ma non vanno pubblicati). Il frontend riceve solo `VUE_APP_CHAT_API_URL` (pubblico) e non la chiave TMDb. Il repository è già pubblico: il codice non è una novità.
- Costo: pacchetti pubblici su GHCR sono gratuiti.
- Dopo la **prima** pubblicazione (fatta solo con la tua approvazione): per ciascuno dei tre pacchetti, Package settings → Change visibility → Public. Da qui in poi i digest sono leggibili senza token.
- Controllo dopo la pubblicazione (lettura): `docker run --rm --entrypoint sh <immagine> -c 'find /app -maxdepth 2 -name ".*"'` deve elencare solo `.env.example`, `.gitignore`, `.dockerignore`, `.gitleaks.toml`.

Alternativa se non vuoi pubblicare: un token `read:packages` nel `docker login` del server (`/root/.docker/config.json`). Più lavoro, nessun vantaggio in sicurezza per questo progetto.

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

## 5. Stato di rollback

- Lo script di deploy (`scripts/deploy_remote.sh`) torna all'ultimo deploy sano letto da `state/current.env`. Oggi `/srv/netflixscout/state/` è vuota: **il rollback automatico non ha un punto a cui tornare finché non c'è una prima release sana.**
- Il rollback manuale disponibile oggi: `netflixscout-backend:tmdb-proxy-fcdf778` (in produzione) e `netflixscout-backend:rollback-bench-1439e3a` (stesso ID immagine), entrambi presenti sul server. Procedura: §4 con l'immagine di ritorno.
- Il frontend non è sul server, quindi un rollback completo a digest richiede **due** immagini GHCR. Nessun rollback del frontend è possibile prima della prima release.
- Test degli script di deploy e rollback, offline con Docker finto: `python3 -m pytest tests/test_deploy_script.py` → 16 passati, incluso il rollback a digest senza pull (`test_digest_mode_rollback_restores_the_previous_digests_without_pulling`).

**Rischio reale**: la prima release con `deploy_remote.sh` ricrea backend e frontend. Se fallisce, non c'è un deploy precedente nello stato e si torna a mano con §4. Per questo la prima release va fatta con un operatore presente.

## 6. Cosa NON fare

- Non impostare `CD_ENABLED=true` prima dei punti 1 e 2 (approvazione e GHCR) e di un tuo via libera scritto.
- Non eseguire `docker compose down`, `down -v`, `docker volume rm` o `docker image prune`.
- Non stampare `.env`, `.env.bak-*` o l'output di `docker inspect` sui campi di ambiente.
- Non modificare Qdrant (`netflixscout-qdrant-1`): nessun comando di questo runbook lo riavvia.
