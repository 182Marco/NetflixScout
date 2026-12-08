# Installazione sul VM (NetflixScout + edge condiviso), da fare UNA volta dal proprietario

Stato: **eseguito**. Il server è in produzione dal 2026-12-06 (NetflixScout) e il Caddy condiviso con Foodsy è attivo dal 2026-12-08.
Questo file resta la procedura di installazione, nell'ordine in cui è stata seguita. Lo stato corrente è in `deploy/RUNBOOK.md`.
Il piano complessivo è in `DEPLOYMENT_HETZNER_PLAN.md` sezioni 32–33 (documento locale del proprietario).

## 0. Prerequisiti
- Server Hetzner in `hel1`, tipo da confermare (vedi piano 32: 8 GB è l'obiettivo), Ubuntu 24.04, Docker Engine con Compose v2 recente
  (per `env_file` e `--env-file` ripetuto; versione da fissare e verificare sul server).
- Volume da 10 GB in `hel1`, già esistente, **non formattato né montato da questi script**: la preparazione del filesystem
  è un passo separato e autorizzato (vedi 2).
- Firewall: 22 dal proprio IP, 80 e 443 ovunque. Nessuna altra porta pubblica. Nessun SSH dai runner GitHub.

## 1. Utenti, directory di sistema, script
```
sudo install -d -m 755 /srv/netflixscout /srv/netflixscout/bin /srv/netflixscout/state /srv/netflixscout/app
sudo install -d -m 700 /srv/netflixscout/secrets          # credenziali di sola lettura GHCR
sudo install -m 755 deploy/host/netflixscout-data-mount  /usr/local/sbin/netflixscout-data-mount
sudo install -m 755 deploy/host/netflixscout-data-umount /usr/local/sbin/netflixscout-data-umount
sudo install -m 755 scripts/pull_release.sh               /srv/netflixscout/bin/pull_release.sh
sudo install -m 644 scripts/release_manifest.py           /srv/netflixscout/bin/release_manifest.py
```
Il validatore sul server (`bin/release_manifest.py`) è quello installato qui, **non** quello contenuto in una release.

## 2. Volume dati
- Leggere l'UUID del filesystem del Volume (già esistente): `sudo blkid -s UUID -o value /dev/disk/by-id/…` (solo lettura).
  **Se `blkid` non trova un filesystem, fermarsi**: non creare filesystem né formattare. Decisione del proprietario.
- `sudo install -d -m 755 /etc/netflixscout && echo '<UUID>' | sudo tee /etc/netflixscout/data.uuid`
- `/etc/fstab`: una riga come `deploy/host/fstab.example` (con l'UUID vero, `nofail`).
- Il drop-in di Docker, perché Docker parta solo dopo il mount:
  ```
  sudo install -d /etc/systemd/system/docker.service.d
  sudo install -m 644 deploy/host/docker.service.d/10-netflixscout-data.conf /etc/systemd/system/docker.service.d/
  sudo systemctl daemon-reload
  ```
- Le directory del Volume (`/srv/data/netflixscout/qdrant_storage`, `/srv/data/netflixscout/cinema`) devono **già esistere** con
  i file copiati dalla macchina locale (vedi piano 32.6). Il mount script non le crea.
- L'archivio delle chat (`/srv/data/netflixscout/archive`) va creato **una volta**, di proprietà dell'utente del container
  (uid 10001), altrimenti il backend non riesce a scrivere il file SQLite: `sudo install -d -o 10001 -g 10001 /srv/data/netflixscout/archive`.

## 3. Rete e proxy condiviso
```
sudo docker network create edge            # una volta sola; idempotente se già esiste (errore "already exists" = ok)
sudo install -d -m 755 /srv/netflixscout/edge
sudo install -m 600 /dev/null /srv/netflixscout/edge/edge.env   # poi scrivere dentro: EDGE_NETFLIXSCOUT_HOST=... (solo questo per il test isolato; EDGE_FOODSY_HOST e EDGE_CADDYFILE=./Caddyfile.shared solo nel layout condiviso)
```
Il proxy è un progetto Compose separato: `deploy/edge/docker-compose.edge.yml` + `deploy/edge/Caddyfile`, avviati con
`docker compose -p edge -f … --env-file /srv/netflixscout/edge/edge.env up -d`. Le certificazioni vanno in `/srv/data/edge/caddy/`
(sul Volume, sotto `edge/`). I nomi dei domini si scelgono quando il proprietario decide il dominio (piano P1).

## 4. Credenziali di sola lettura per GHCR
- Un token GitHub **fine-grained** o classico con SOLO `read:packages`, intestato al proprietario, scadenza impostata.
- Sul server: `sudo docker login ghcr.io -u <utente> --password-stdin` (il token da stdin, mai in un file del repository).
  Le credenziali finiscono in `/root/.docker/config.json` (600). Il server non ha alcun permesso di scrittura su GHCR né su GitHub.
- I pacchetti restano **privati** (decisione approvata). Verificare che il token NON possa pubblicare: test manuale con `docker push` a un tag di prova
  deve fallire (da fare solo con autorizzazione).

## 5. Timer di rilascio
```
sudo install -m 644 deploy/host/netflixscout-release.service /etc/systemd/system/
sudo install -m 644 deploy/host/netflixscout-release.timer   /etc/systemd/system/
sudo install -m 600 /dev/null /etc/netflixscout/pull.env     # scrivere dentro: DOMAIN=<host pubblico NetflixScout>
sudo systemctl daemon-reload
sudo systemctl enable --now netflixscout-release.timer
```
Il timer parte solo dopo che la pipeline ha pubblicato una prima release (`netflixscout-release:prod`). Prima di allora
`pull_release.sh` fallisce con "cannot pull the release image" senza cambiare nulla: è il comportamento atteso.

## 6. Cosa non fa mai nessuno di questi passi
- Non formatta, non inizializza, non cancella il Volume.
- Non cancella Qdrant né le collezioni vecchie.
- Non modifica i database originali.
- Non tocca Northflank né i workflow GitHub di Foodsy.

## 7. Ordine per la prima accensione (da autorizzare uno per uno)
1. Passi 1–4 (preparazione, nessun traffico).
2. Prima release pubblicata dalla CD (`cd-release`, `CD_ENABLED=true` solo al momento).
3. Verifica con `systemctl status netflixscout-release.service` e `docker compose ps`.
4. Solo dopo: `hetzner_ondemand.sh wake` e i controlli di `/api/ready`.

## 8. Dipendenze di sistema richieste dagli script (da verificare sul server, non installate da noi)
- `bash`, `curl`, `python3` (stdlib, nessun pacchetto Python), `flock` e `install` (util-linux/coreutils), `mktemp`, `sed`, `awk`.
- Docker Engine con il plugin `docker compose` (v2). Nessun `docker-compose` v1.
- systemd (per i timer). Su macOS gli stessi script non girano: i test li eseguono con comandi finti.
- Per il benchmark: `scripts/bench_host.sh` usa solo `free`, `df`, `docker stats --no-stream`, `/proc/loadavg`.
