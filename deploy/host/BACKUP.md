# Backup di NetflixScout: strategia e verifica del ripristino (PROGETTO, nulla eseguito)

Regola base: il backup è **indipendente dal Volume** (altro disco, altra macchina o altro provider). Il Volume si può
rompere, essere cancellato con il server o essere montato per errore: il backup non deve dipendere da lui.
Nessuna rotazione o cancellazione automatica: la pulizia è manuale, con anteprima (`--dry-run`).

## 1. Cosa va salvato
| Oggetto | Dove sta | Dimensione (dato noto) | Note |
|---|---|---|---|
| Qdrant: `wikipedia_films_it_v3`, `wikipedia_series_it_v1` | `/srv/data/netflixscout/qdrant_storage` | circa 2,0 GB su disco (dato del handoff, da ricontrollare) | i vettori sono in RAM e su disco; si salva con lo snapshot |
| Database cinema `cinema.v4.candidate6.sqlite3` | `/srv/data/netflixscout/cinema/` | circa 1,04 GiB | file immutabile fra una build e l'altra: basta il digest |
| Archivio delle chat `archive.sqlite3` | `/srv/data/netflixscout/archive/` | piccolo (50 chat, solo testo) | scritto dal backend a ogni turno: copia con `sqlite3 archive.sqlite3 ".backup COPIA.sqlite3"` (a caldo) |
| Manifest di rilascio e stato | `/srv/netflixscout/state/current.env`, `deploy.env` | pochi KB | contengono digest, non segreti |
| File con segreti | `/etc/netflixscout/pull.env`, `/srv/netflixscout/.env`, `/srv/netflixscout/edge/edge.env` | pochi KB | **solo cifrati**, mai in chiaro su un supporto esterno |

Totale per una copia completa: circa 3,1 GB (dati) + poche decine di KB (configurazione).

## 2. Frequenza e conservazione proposte
- **Qdrant**: snapshot settimanale (online, vedi sezione 3) e uno prima di ogni cambio di collezione.
- **Cinema**: copia alla build e controllo del digest (`sha256sum`) una volta a settimana.
- **Archivio chat**: copia settimanale con `sqlite3 … ".backup"` (a caldo, anche mentre il backend scrive).
- **Configurazione e manifest**: a ogni rilascio (il manifest è già versionato con il tag).
- **Segreti**: una volta, cifrati, e a ogni modifica. Mai nel repository.
- **Conservazione**: 4 snapshot settimanali + 1 mensile. Il calcolo: 4 × 3,1 GB + 1 × 3,1 GB ≈ 16 GB fuori dal server
  (con la deduplicazione di restic ne occupa meno; la stima è da verificare alla prima copia).

## 3. Come si salva (strumenti proposti, da approvare)
- **Qdrant online** (server acceso, senza fermare la ricerca):
  ```bash
  curl -s -X POST http://127.0.0.1:6333/collections/wikipedia_films_it_v3/snapshots     # crea lo snapshot sul server
  curl -s http://127.0.0.1:6333/collections/wikipedia_films_it_v3/snapshots             # elenca i nomi
  curl -s -o /root/backup/films_v3.snapshot http://127.0.0.1:6333/collections/wikipedia_films_it_v3/snapshots/<NOME>
  ```
  Lo snapshot è creato dentro lo storage di Qdrant: va poi scaricato e il file sul server va rimosso solo con una
  decisione esplicita (rimozione manuale, mai automatica). Lo snapshot scrive sul Volume: serve autorizzazione.
- **Qdrant a freddo** (per i cambi grossi): `scripts/backup_qdrant_storage.py backup --storage … --dest NUOVA_CARTELLA`
  con Qdrant fermo; lo script verifica la copia. Più sicuro, ma fa un'interruzione di pochi minuti.
- **Trasferimento e cifratura**: `restic` con repository fuori dal server (per esempio un Storage Box di Hetzner o un
  disco del proprietario via SSH). `restic backup` cifra e deduplica; `restic check` verifica l'integrità.
  Scelta da confermare dal proprietario (costo e dove conservare le chiavi di cifratura).
- **Cinema**: `sha256sum` del file e copia; sul ripristino `PRAGMA integrity_check` sulla copia (in sola lettura).

## 4. Ripristino e verifica (da fare su una copia, MAI sul Volume di produzione)
1. Ripristina in una cartella **nuova** (es. `/root/restore-test/`), non nel percorso di produzione.
2. Qdrant di prova su una porta diversa (es. 6400) con lo storage ripristinato; **non** toccare il Qdrant di produzione.
3. Verifica Qdrant: `points_count` di ciascuna collezione uguale al manifest del backup; 100 punti scelti a caso,
   il vettore recuperato con `retrieve` deve avere lo stesso hash registrato al backup.
4. Verifica cinema: digest uguale al manifest e `PRAGMA integrity_check` = `ok` in sola lettura.
5. Verifica applicazione: avviare il backend di prova con `VECTORSTORE_QDRANT_URL` puntato alla porta 6400 e
   `GET /ready` = 200 (il controllo legge solo, non scrive).
6. Annotare esito, data e hash nel rapporto di ripristino. Un backup non verificato NON conta.
7. Il ripristino sul Volume reale è un'operazione separata, con autorizzazione e con il backup pre-ripristino già fatto.

## 5. Rischi
- Un backup dello stesso Volume non protegge da cancellazione o corruzione del Volume.
- Lo snapshot Qdrant consuma spazio sul Volume finché non viene rimosso: controllare `df` prima.
- Il file con i segreti non deve mai finire in chiaro in un backup esterno.
- Le chiavi di cifratura di restic vanno conservate fuori dal server: senza di esse il backup è inutile.
