# Analisi delle risorse per la VM Oracle Always Free

> **Correzione (2026-12-06):** nella configurazione «B, circa 2 CPU» il backend aveva **0,4 CPU** e Qdrant 1,6 (`docker update --cpus` sui due container, verificato nel cgroup `20000`/`40000` su 100000), non 2 CPU. La prova non dimostra che 2 vCPU interi bastino per il backend; il dato utile è il confronto tra 0,2 e 0,4 CPU sul backend. Il progetto Oracle non è più quello in corso (la destinazione è Hetzner CPX22). Il rischio di timeout di `/ready` con poca CPU resta reale e va verificato sul server; vedi `DEPLOYMENT_HETZNER_STORICO_TEST_2026-12-06.md` §3.1–3.3.

Data delle misure: 2026-12-05. Obiettivo: decidere se NetflixScout regge su 1 OCPU con 6 GB di RAM, oppure se conviene 2 OCPU.

## Esito in breve

- **6 GB di RAM bastano** per i componenti misurati, con margine ampio: circa 0,6–0,7 GB per Qdrant e backend a regime, più il sistema operativo e Docker.
- **1 OCPU non è dimostrato sufficiente.** Con la CPU limitata a circa un core, il backend non regge 16 richieste `/ready` contemporanee: la mediana sale a 14,6 s e 7 richieste su 600 vanno in timeout. Qdrant regge bene (ricerche con p95 sotto 200 ms, nessun errore).
- **Consiglio: 2 OCPU.** La RAM da 12 GB non è dimostrata necessaria: 2 OCPU con 6 GB sono coerenti con le misure. Su Oracle le due risorse si scelgono separatamente (la quota gratuita è fino a 4 OCPU e 24 GB in totale), quindi non serve aspettare la disponibilità del taglio da 12 GB se ritarda.
- Le misure sono sul Mac, non sull'ARM della VM. La prova conclusiva resta da fare sulla VM reale (vedi «Verifiche ancora necessarie»).

## 1. Architettura analizzata

Stack Docker di sviluppo già in esecuzione, costruito con `docker-compose.yml` e `.claude/plans/docker.md`. Le misure sono sullo stack reale, senza modifiche a codice, Dockerfile o compose.

| Servizio | Immagine | Dimensione immagine | Ruolo |
|---|---|---|---|
| qdrant | `qdrant/qdrant:v1.20.0` | 281 MB | Ricerca vettoriale su 5 collezioni |
| backend | `netflixscout-backend:dev` | 410 MB | API FastAPI, un solo worker, cronologia in memoria |
| frontend | `netflixscout-frontend:dev` | 76 MB | Nginx con l'app statica |

Dati:

| Dato | Dimensione | Note |
|---|---|---|
| Volume `netflixscout_qdrant_storage` | 3,4 GB | Cinque collezioni, di cui solo due lette dall'app |
| `wikipedia_series_it_v1` | 1,02 GB | Usata |
| `wikipedia_films_it_v3` | 0,54 GB | Usata |
| `netflix_scout`, `wikipedia_films_it`, `wikipedia_films_it_v2` | 0,60 + 0,67 + 0,70 GB | Non lette dall'app: circa 2 GB inutilizzati |
| `cinema.v4.candidate6.sqlite3` | 1,07 GB | Montato in sola lettura nel backend |

SQLite non ha un processo suo: è un file letto dal backend, quindi il suo uso di memoria compare nella cache di sistema, non nella RAM del container.

Differenza di architettura: il Mac è x86_64, la VM Oracle è ARM64 (Ampere). Le immagini misurate sono x86_64. Il codice Python è puro o ha wheel ARM, ma le prestazioni per core e la gestione della memoria cambiano: il confronto è indicativo.

## 2. Metodologia

**Ambiente di misura**: MacBook con i7-4980HQ (4 core, 8 thread), 16 GB di RAM. Docker Desktop ha assegnato alla sua VM 4 CPU e 7,75 GiB.

**Strumenti**: `docker stats` campionato ogni circa 3 secondi per container (CPU, RAM, stato di salute), più un generatore di carico che gira nella rete interna di Docker (nessuna porta pubblicata sull'host).

**Carico**, con soli componenti senza modello:
- ricerche vettoriali su Qdrant con vettori già memorizzati (1 richiesta alla volta, poi 8 e 16 in parallelo);
- `/ready` del backend (sola lettura, nessun modello) e `/settings`, con 16 richieste in parallelo.

**Non eseguito per vincolo**: ricerche complete con il planner, il parser, l'embedding della domanda e il riordino. Tutti chiamano OpenAI (a pagamento). Non ho generato embedding, né fatto chiamate a pagamento.

**Fasi**: avvio (riavvio dei container esistenti, senza ricreare né toccare i volumi), riposo a regime, carico, riposo finale per verificare la memoria.

**Limiti di CPU**: simulati con `docker update --cpus` sui container. Ho verificato che il limite è attivo nel cgroup prima di ogni carico (`/sys/fs/cgroup/cpu.max`), e che alla fine è rimosso (`max`). Il limite va impostato **dopo** il riavvio: se impostato prima, il riavvio lo perde. Le prove in cui il limite non risultava attivo sono scartate (vedi sezione 6).

## 3. Risultati misurati

### 3.1 Stack senza limiti (4 CPU, base)

| Container | RAM prima del riavvio | RAM a regime | RAM dopo il carico | CPU a regime | CPU durante il carico (media / picco) |
|---|---|---|---|---|---|
| qdrant | 402 MiB | 996–1002 MiB | 1002 MiB (stabile 17 min) | 1,4% | 31% / 344% |
| backend | 121 MiB | 119 MiB | 179 MiB (stabile 17 min) | 5,9% | 147% / 248% |
| frontend | 6 MiB | 5 MiB | 5 MiB | 0,3% | 0,4% / 10% |

Avvio dopo il riavvio: qdrant `healthy` dopo 97 s, backend dopo 95 s, frontend dopo 6 s. Durante l'avvio la CPU di qdrant ha toccato 465% e quella del backend 592% (il caricamento usa più thread).

Latenze (base, 4 CPU):

| Prova | Richieste | Concorrenza | p50 | p95 | Errori |
|---|---|---|---|---|---|
| Qdrant, ricerca vettoriale | 100 | 1 | 58 ms | 240 ms | 0 |
| Qdrant, ricerca vettoriale | 400 | 8 | 31 ms | 82 ms | 0 |
| Qdrant, ricerca vettoriale | 400 | 16 | 43 ms | 83 ms | 0 |
| Backend `/ready` | 600 | 16 | 1137 ms | 2095 ms | 0 |
| Backend `/settings` | 300 | 16 | 33 ms | 40 ms | 0 |

### 3.2 Con limite di CPU (simulazione, limiti verificati)

I limiti sono applicati ai due container insieme. La ripartizione tra Qdrant e backend è una mia scelta: su Oracle i due processi condividono le CPU in modo libero.

| | Configurazione A: circa 1 CPU (Qdrant 0,8 + backend 0,2) | Configurazione B: circa 2 CPU (Qdrant 1,6 + backend 0,4) |
|---|---|---|
| Qdrant, singola richiesta (p50 / p95) | 6 / 9 ms | 10 / 15 ms |
| Qdrant, 8 in parallelo (p50 / p95) | 54 / 92 ms | 51 / 100 ms |
| Qdrant, 16 in parallelo (p50 / p95) | 99 / 184 ms | 104 / 198 ms |
| Backend `/ready`, 16 in parallelo (p50 / p95 / max) | **14,6 s / 24,6 s / 30 s** | 6,9 s / 12,8 s / 18 s |
| Errori `/ready` | **7 su 600 (timeout a 30 s)** | 0 |
| Backend `/settings`, 16 in parallelo (p50 / p95) | 288 / 306 ms | 111 / 275 ms |
| CPU backend durante il carico (media / picco) | 20% / 24% (limite 20%) | 42% / 57% (limite 40%) |
| RAM a regime qdrant / backend | ~500 MiB / ~170 MiB | ~400 MiB / ~175 MiB |

Lettura:
- Qdrant regge bene in entrambe: la ricerca vettoriale è leggera, con latenze sotto 200 ms anche con 16 richieste in parallelo.
- Il collo di bottiglia è il `/ready` del backend. Ogni chiamata apre un client Qdrant nuovo, chiede la collezione e legge il file SQLite (`web_api/readiness.py`), quindi costa CPU (sul Mac ~1 s di latenza già con 4 core). Con un solo core va in timeout sotto una raffica di 16. Il `/ready` è chiamato dal controllo di salute di Docker ogni 10 s, quindi il costo reale è basso; il rischio è solo se più client lo martellano.
- La latenza di `/ready` sotto carico è il dato più sensibile alla CPU: passa da 6,9 s a 14,6 s con quasi la metà di CPU.
- Le chat reali non sono misurate: il loro tempo è dominato dall'attesa di OpenAI (secondi), non dalla CPU del backend. Questo spiega perché il carico reale potrebbe essere molto più leggero della raffica sintetica, ma non lo dimostra.

## 4. Confronto e configurazione consigliata

| Risorsa | Misura | Giudizio |
|---|---|---|
| RAM a regime (qdrant + backend + frontend) | 0,7–1,1 GiB, secondo la prova | Ampio margine in 6 GB, anche con il sistema operativo (~0,5–1 GB) e Docker |
| Picco RAM osservato | ~1 GiB (qdrant, 1033 MiB durante il carico) | Sotto 2 GiB: 6 GB restano liberi |
| CPU per ricerche vettoriali | Latenza sotto 200 ms con 16 in parallelo | Sufficiente anche con 1 CPU |
| CPU per `/ready` sotto raffica | Timeout con ~1 CPU | Insufficiente con 1 CPU; con 2 CPU senza errori |
| Avvio di Qdrant | Misurato solo senza limite (22–97 s) | **Non misurato sotto limite**: con 1 CPU sarà più lento |

**Verdetto sulla domanda posta**: 1 OCPU e 6 GB **non sono dimostrati sufficienti**. La RAM è a posto; la CPU con 1 solo core è al limite sulla parte che può essere sollecitata (`/ready` sotto raffica, avvio di Qdrant).

**Configurazione consigliata: 2 OCPU**. Sulla RAM, 6 GB bastano per le misure; 12 GB darebbero solo più margine, non dimostrato necessario. Se il taglio da 12 GB non è disponibile subito, 2 OCPU con 6 GB è la scelta da fare, senza aspettare.

Numero di utenti: le misure non dimostrano un numero preciso di utenti simultanei per una chat reale, perché la chat (con OpenAI) non è stata misurata. Per una demo a basso traffico la configurazione B è adeguata; per un carico sostenuto servirebbe misurare il percorso completo con la chiave, prima di dichiarare un numero.

## 5. Limiti della misura

- **Mac x86, non ARM**: le prestazioni per core dell'Ampere non sono quelle dell'i7. I valori assoluti non si trasferiscono; regge solo il confronto relativo tra configurazioni.
- **Nessun percorso di chat completo**: planner, parser, embedding, riordino e `cinema_sql` non sono stati eseguiti, per il vincolo sulle chiamate a pagamento. Il consumo reale per turno è sconosciuto.
- **Durata breve**: circa un'ora di misura in totale. La crescita della memoria è osservata solo per circa 17 minuti dopo il carico.
- **Ripartizione CPU simulata**: il limite di ciascun container è una mia scelta, e il carico è sintetico.
- **Stack di sviluppo, non produzione**: la produzione aggiunge Caddy e ha porte diverse. Caddy non è stato misurato, ma è un proxy leggero.
- **Variabilità di Qdrant**: la RAM a regime dopo il riavvio è risultata ~1 GB in una prova e ~400–500 MiB in altre. Non ho una spiegazione verificata. Per il dimensionamento conta il valore alto (1 GB).
- **Memoria del database**: il file SQLite non appare nella RAM del container, ma usa la cache del sistema operativo, che la VM deve avere.

## 6. Prove scartate e perché

Quattro serie di prove con limiti di CPU non sono valide. Nel cgroup, prima del carico, il limite **non era attivo** (`cpu.max: max`): il riavvio con `docker compose restart` lo perdeva, perché il limite era stato impostato prima del riavvio. Quelle misure sono state escluse dall'analisi. La correzione è descritta in 2: limite applicato dopo il riavvio e verificato prima del carico. Non sono usate in 3.2: la tabella deriva solo dalle prove corrette `post1` e `post2`.

## 7. Rischi

- Scegliere 1 OCPU: il backend può andare in timeout sotto carico concorrente, e Qdrant può avviarsi lentamente dopo un riavvio.
- Crescita della memoria nel lungo periodo: non misurata. La cronologia è in memoria nel backend e cresce con le conversazioni.
- Il volume Qdrant include 2 GB di collezioni non lette dall'app: occupano disco e cache sulla VM. Rimuoverle è una decisione sui dati, da prendere separatamente con un backup.
- ARM: le wheel Python e le immagini devono essere costruite per `linux/arm64`. Il workflow di CD è già predisposto, ma non è ancora stato eseguito.

## 8. Verifiche ancora necessarie

1. Misurare la VM reale (2 OCPU) con lo stesso script: avvio, riposo, `/ready` e ricerche sotto carico.
2. Misurare il percorso completo di una chat con la chiave reale, solo con autorizzazione esplicita e un numero limitato di turni: consumo di RAM e CPU per turno.
3. Misurare la crescita della memoria su più ore con traffico reale.
4. Misurare l'avvio di Qdrant sotto limite (1 e 2 CPU), che qui non è stato possibile isolare.
5. Confermare che la build ARM dell'immagine backend funzioni (sul runner `ubuntu-24.04-arm`).

## 9. Strumenti e riproducibilità

Gli strumenti sono fuori dal repository, in `~/.cache/nf-measure/`: `sampler.sh` (campionamento di `docker stats`), `load.py` (carico sulla rete interna) e gli script di esecuzione delle prove. Il file di override dei limiti è in `~/.cache/nf-measure/nf-measure-override.yml`, mai usato per ricreare container. Nessun container è stato eliminato, nessun volume modificato, nessun embedding generato, nessun deploy o risorsa Oracle creata.
