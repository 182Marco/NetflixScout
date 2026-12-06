# Benchmark di NetflixScout su un server da 4 GB (procedura, NON ancora eseguita)

Obiettivo: decidere se lo stack sta su 4 GiB con margine, misurando, senza ridurre i limiti a priori.
Esegui solo con autorizzazione esplicita (accesso al server). Tutti i comandi di misura sono in sola lettura;
il carico usa solo GET e ricerche Qdrant (nessuna chiamata OpenAI, nessuna scrittura).

## 0. Distinguere i numeri
- **Limiti configurati**: `mem_limit` nei Compose (`scripts/ram_budget.py`). Sono tetti, NON consumi.
- **Consumi osservati**: `docker stats`, `free`, `memory.stat` dei cgroup (sezione 2). Solo questi dicono quanto serve.
- **Margine**: `MemAvailable` dell'host nel picco, più lo swap usato.

## 1. Prerequisiti (nessuna modifica)
- Stack acceso e `healthy` (`docker compose -p netflixscout ps`), Qdrant con le due collezioni di produzione.
- Nessun altro carico sul server durante la prova (Foodsy è su Northflank: il server deve contenere solo NetflixScout).
- Copia dei file CSV in una cartella fuori dal Volume (es. `/root/bench/`): il benchmark non scrive nel Volume.

## 2. Campionamento (sola lettura)
```bash
# campione ogni 10 s per 60 campioni (10 minuti), memoria, swap, load, disco e docker stats per container
OUT=/root/bench/rest.csv SAMPLES=60 INTERVAL=10 DATA_PATH=/srv/data scripts/bench_host.sh

# anon (memoria reale) e file (cache, recuperabile) per container, cgroup v2 di Docker
for c in netflixscout-qdrant-1 netflixscout-backend-1 netflixscout-frontend-1 edge-caddy-1; do
  id=$(docker inspect -f '{{.Id}}' "$c")
  printf '%s ' "$c"; grep -E '^(anon|file) ' "/sys/fs/cgroup/system.slice/docker-${id}.scope/memory.stat" | tr '\n' ' '; echo
done
# pressione di memoria del kernel (PSI): avg10 alto = il sistema sta reclamando memoria
cat /proc/pressure/memory
# OOM killer: deve restare vuoto
dmesg -T | grep -i 'out of memory' || echo "no OOM events"
```

## 3. Fasi (ciascuna con il proprio CSV)
| Fase | Durata | Carico | Comando |
|---|---|---|---|
| A. Riposo | 10 min | nessuno | solo `bench_host.sh` (sopra) |
| B. Carico normale | 10 min | 2 richieste in parallelo | `scripts/bench_load.py --get ready=http://127.0.0.1:8010/ready --get home=http://127.0.0.1:8080/ --qdrant http://127.0.0.1:6333 --collection wikipedia_series_it_v1 --requests 600 --concurrency 2 --out /root/bench/normal.csv` (in parallelo `bench_host.sh`) |
| C. Picco | 10 min | 12 richieste in parallelo | come B con `--requests 2000 --concurrency 12 --out /root/bench/peak.csv`; poi stessa cosa su `wikipedia_films_it_v3` |
| D. Ritorno a riposo | 10 min | nessuno | `bench_host.sh`: la memoria torna al livello di A? |
| E. Indicizzazione | — | NON eseguita sul server di produzione | un bulk upsert tocca le collezioni vive e costa embedding. Se serve, solo su una collezione di prova copiata e con autorizzazione separata |
Per la prova del solo backend e della chat con RAG reale (embedding OpenAI, a pagamento): **fuori da questa procedura**, serve un'autorizzazione separata.

## 4. Soglie proposte (da confermare prima del test)
| Grandezza | Passa | Allarme (fermare il carico) |
|---|---|---|
| `MemAvailable` dopo 2 min di riscaldamento | ≥ 1024 MiB in ogni campione | < 512 MiB per 60 s |
| Swap usato | 0 a riposo; picco ≤ 256 MiB | > 512 MiB o in crescita continua |
| `OOMKilled` / eventi OOM | nessuno | qualunque |
| `anon` di Qdrant durante il picco | cresce ≤ 10% rispetto alla fase A | cresce > 25% |
| Errori HTTP (5xx e fallimenti) | ≤ 0,5% | > 2% |
| Qdrant `points/query` p95 (fase B) | ≤ 200 ms | > 1000 ms |
| `/ready` p95 | misurare, nessuna soglia fissa prima della misura | — |
| PSI memoria `avg10` nel picco | ≤ 10 | > 40 per 60 s |
Nota: le soglie `/ready` del piano (300 ms) sono un'ipotesi; `/ready` apre un client Qdrant a ogni chiamata.

## 5. Interpretazione
- Se nel picco `MemAvailable` resta sopra la soglia e `file`(cache) è la parte più grande di Qdrant: la memoria è recuperabile, il rischio è la latenza, non l'OOM.
- Se `anon` di Qdrant o del backend cresce durante il picco e non torna in D: c'è un rischio OOM reale, da trattare prima del go-live (vettori `on_disk`, tetto del backend, o 8 GB).
- Non cambiare i `mem_limit` durante la prova. Qualunque modifica va fatta dopo, con una nuova misura.

## 6. Ordine di interruzione (se una soglia di allarme scatta)
1. Ferma il generatore di carico (`bench_load.py`, Ctrl-C) **per primo**.
2. Non fermare Qdrant con `kill -9`; non usare `docker compose down -v`; non eliminare collezioni o volumi.
3. Annota l'ora e salva i CSV prima di qualunque altra azione.

## 7. Stato del primo tentativo (2026-12-06, sessione 10): NON eseguito
- Server: Docker 29.1.3 e Compose 2.40.3 installati; swap 2 GiB attivo (runtime, non in fstab); `/root/bench/tools/` con `bench_host.sh` e `bench_load.py`. Volume `/dev/sdb` ext4 con UUID atteso, **non montato**.
- Bloccanti: immagini GHCR non scaricabili senza token di sola lettura (HTTP 403 anonimo); dati Qdrant e cinema assenti dal Volume (il trasferimento richiede autorizzazione). Dettagli e decisioni: `DEPLOYMENT_HETZNER_PLAN.md` §42.
- Riferimento del riposo del solo sistema operativo (senza stack): RAM usata ~490 MiB, buff/cache ~1,07 GiB, disponibile ~3,3 GiB, swap 0.
- Rollback del lavoro preparatorio: `swapoff /swapfile && rm /swapfile`; `apt-get purge -y docker.io docker-compose-v2`; `rm -rf /root/bench`.

## 8. Risultato del benchmark su 4 GB (2026-12-06, sessione 10 bis)
Eseguito sul server reale (CPX22, 2 vCPU, 3,8 GiB RAM, 2 GiB swap). Stack: Qdrant 1.20.0 (2 GiB) + backend (1 GiB), senza frontend né Caddy. Dati su Volume `/srv/data`. Dettagli e checksum: `DEPLOYMENT_HETZNER_PLAN.md` §43–44. CSV: `DEPLOYMENT_HETZNER_WORK/benchmark/results/run1` e `run2` (copia fuori dal server e dal Volume).

| Fase (run2, 10 min salvo dove indicato) | Richieste | Errori | p50 ms | p95 ms | Note |
|---|---|---|---|---|---|
| A riposo | — | — | — | — | RAM usata ~950 MiB |
| B normale, combinato, conc. 2 | 44.000 (73 rps) | 0 | /ready 64, /health 3, Qdrant 5 | /ready 157, /health 13, Qdrant 7,5 | max Qdrant 1,6 s (un solo caso) |
| C picco, combinato, conc. 12 | 40.000 (65 rps) | 0 | /ready 444, /health 90, Qdrant 6 | /ready 611, /health 233, Qdrant 9 | max /ready 983 ms |
| C picco, Qdrant serie, 5 min | 162.000 (548 rps) | 0 | 20 | 34 | max 96 ms |
| C picco, Qdrant film, 5 min | 158.000 (536 rps) | 0 | 21 | 35 | max 84 ms |
| D riposo dopo il picco | — | — | — | — | torna al livello di A |

**Memoria e swap (misurati)**
- Memoria di sistema: usata massima ~1.051 MiB, disponibile minima ~2.762 MiB durante tutto il run.
- Swap: 0 nei campioni durante il carico; 512 KiB in un controllo finale isolato (pagine di sistema). Non è RAM aggiuntiva.
- Qdrant: picco ~420 MiB su limite 2 GiB; anonima ~300 MiB, cache dei file (vettori mappati) ~120 MiB. La cache può crescere fino a ~1,7 GiB quando i vettori sono tutti caldi (osservato subito dopo il ripristino in run1): è memoria recuperabile dal kernel, non consumo.
- Backend: picco ~186 MiB su limite 1 GiB; CPU massima ~143% (su 200%).
- OOM: nessun evento (`dmesg`). Riavvii spontanei: 0. Errori nei log di backend e Qdrant: 0.
- PSI memoria: `avg10` 0 durante il carico.

**Riavvio controllato (run1, fase E)**: `docker restart` del backend: healthy dopo 7 s, `/ready` 200. `docker restart` di Qdrant: healthy dopo 11 s, collezioni `green` (serie 101.706, film 41.138), `/ready` 200. Nessun `kill -9`.

**Decisione**: 4 GB bastano per lo stack NetflixScout testato (Qdrant + backend + database cinema) sotto carico in sola lettura: margine di ~2,7 GB di RAM disponibile nel picco, swap non necessario, nessun OOM, latenze stabili, recupero dopo riavvio in pochi secondi.

**Limiti (da chiudere prima del go-live)**
1. Il percorso RAG della chat (embedding OpenAI, riordino LLM, strumento cinema via API) NON è misurato: richiede chiamate a pagamento. Il consumo del backend sotto chat reale può essere più alto di 186 MiB. Serve un test di chat autorizzato.
2. Frontend `marco-m-netflix` e Caddy non sono stati avviati (perimetro e divieto di esposizione pubblica).
3. Il generatore di carico gira sullo stesso server (2 vCPU): la CPU misurata include anche il generatore.
4. Un solo caso Qdrant a 1,6 s in run2 (fase B): isolato, non ricorre nelle fasi di picco.

## 9. Test della chat RAG reale: PREPARATO, NON ESEGUITO (sessione 10 quater)
- Stato: script `DEPLOYMENT_HETZNER_WORK/benchmark/chat_rag_test.py` (compilato; rifiuta senza `CHAT_RAG_AUTHORIZED=yes`). Usa `POST /conversations` e `POST /conversations/{id}/messages` (SSE, eventi `answer_delta {"text"}`, `error {"code"}`, `done`, come da `web_api/contracts/chat_stream.md`).
- Chiamate a pagamento per turno RAG film: classificatore (`gpt-4o-mini`) 1, planner (`gpt-5.6-luna`) 1, parser RAG (`gpt-5.6-luna`) 1, embedding (`text-embedding-3-large`) 1, riordino (`gpt-5.6-sol`) 1, risposta finale 1: **6**. Turno serie uguale; turno cinema 3–4; turno bloccato 1. Test previsto: 6 turni + 1 ripetizione = circa 30–40 chiamate, tetto consigliato 60 (passi extra del planner inclusi).
- Costo in USD: **non verificato** (listino OpenAI non consultato in questa sessione). Da fissare prima dell'autorizzazione.
- Prerequisiti sul server NON ancora soddisfatti: `OPENAI_API_KEY` reale in `/srv/netflixscout/.env` (oggi segnaposto) e riavvio del backend per rileggere l'env; `VUE_APP_TMDB_API_KEY` e `OMDB_API_KEY` reali se si vogliono locandine e punteggi (senza, gli strumenti danno errore controllato).
- Criteri di superamento proposti: 0 errori di sistema (5xx, timeout) su 6 turni; `/ready` 200 e collezioni `green` prima e dopo; RAM backend sotto 800 MiB di picco e in nessuna crescita tra turno iniziale e ripetizione (variazione < 10%); sistema con almeno 1 GB disponibili; nessun OOM; latenza turno RAG film (end-to-end) registrata e riportata, senza soglia fissata prima della misura.
