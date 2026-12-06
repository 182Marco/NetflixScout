# Confronto costi e risorse: NetflixScout + Foodsy

Data: 2026-12-06. Stato: analisi completata, nessuna risorsa creata, nessun deploy, nessuna chiamata a pagamento, nessun codice o piano modificato.

Come leggere i dati. Ogni valore porta una sigla:
- **[MISURATO]** misurato da me con Docker in questa sessione o nelle misure precedenti.
- **[REPO]** ricavato dai file dei repository.
- **[CONSOLE]** prezzo letto dalla console Hetzner (IVA non indicata nello screenshot).
- **[FONTE SECONDARIA]** prezzo da aggregatori, non verificato sul sito del provider.
- **[STIMA]** calcolo mio a partire dai dati sopra.
- **[IPOTESI]** non ancora verificato.

---

## 1. Stato dei progetti

### 1.1 NetflixScout

Architettura [REPO]: quattro servizi in Docker Compose (`docker-compose.prod.yml`): Qdrant 1.20.0, backend FastAPI (un worker), frontend Nginx con app statica, Caddy come unico ingresso HTTPS. Dati fuori dalle immagini sotto `/srv/netflixscout`.

RAM e CPU [MISURATO, Mac x86, Docker Desktop, vedi `ORACLE_RESOURCE_ANALYSIS.md`]:
- Qdrant: 400–1000 MiB a regime, circa 1 GB durante il carico.
- Backend: 120–180 MiB.
- Frontend: circa 5 MiB.
- Con 1 vCPU simulato, `/ready` con 16 richieste parallele ha prodotto 7 timeout su 600. Con 2 vCPU nessun errore.
- Ricerche vettoriali: p95 sotto 200 ms anche con 16 richieste parallele.

Disco [REPO + MISURATO]:
- Volume Qdrant 3,4 GB, di cui circa 2 GB in collezioni che l'app non legge.
- Database cinema 1,07 GB (sola lettura).
- Immagini Docker: backend 410 MB, Qdrant 281 MB, frontend 76 MB; Caddy non misurato (stima circa 50 MB).
- Stima disco totale: circa 5–6 GB di dati e immagini, più il sistema operativo (circa 5 GB). Con le collezioni inutilizzate spostate fuori, circa 4 GB di dati.

Processi periodici [REPO]: nessuno. Nessuna chiamata a terzi dal backend durante la chat tranne OpenAI, che costa per turno e non usa CPU locale.

Riduzioni possibili senza compromettere il funzionamento [STIMA]: rimuovere le collezioni non lette (2 GB di disco, da decidere con backup); lo swap da 4 GB come margine.

### 1.2 Foodsy (`~/Desktop/deliveBoo`)

Architettura [REPO]: Laravel 7 (PHP ^7.2.5 | ^8.0) con Blade per il pannello ristoratori, Vue 2 per il sito clienti (compilato con Laravel Mix), Apache + mod_php nel Dockerfile. Database SQLite su Render; MySQL solo per lo sviluppo locale. Pagamenti Braintree lato client. Email via SMTP. Immagini dei piatti salvate sul disco locale (`Storage::put('plates-imgs')`).

Piano di deploy: **non esiste una cartella `.claude/plans/` nel repository.** Il deploy previsto è dato da `render.yaml` (servizio `deliveboo-laravel`, `plan: free`, runtime Docker, SQLite su `/var/www/html/database/database.sqlite`) e da `Dockerfile` (`php:8.2-apache`). Nessun altro documento di pianificazione per l'infrastruttura. Non ho modificato nulla.

**Problemi trovati con la build reale [MISURATO]:**
1. **Con il Dockerfile attuale (`php:8.2-apache`) la build fallisce.** `composer install` fallisce nello script `package:discover`: Laravel 7 non è compatibile con PHP 8.2, i *deprecation notice* di PHP vengono trasformati in errori fatali. Questo significa che il deploy su Render con la versione attuale del Dockerfile non può funzionare. Log: `scratchpad/foodsy_build.log`.
2. **Con PHP 8.0 la build riesce** (`php:8.0-apache`, la versione indicata dal progetto in `SETUP_LOCALE.md`). Per la misura ho usato una copia del Dockerfile in cartella scratch, con repository Debian archiviati puntati su `archive.debian.org`. Il repository non è stato modificato.
3. **Apache serve la radice del progetto, non `public/`.** Il Dockerfile non imposta `DocumentRoot`: senza correzione, la home risponde 403 e le API 404. Per la misura ho puntato `DocumentRoot` a `public/` dentro il container di prova.
4. **Nessuna migrazione all'avvio.** Il database SQLite non esiste finché non si esegue `php artisan migrate --seed` a mano.

Costi a Render del piano attuale [FONTE SECONDARIA + REPO]: il piano `free` costa zero, ma:
- nessun disco persistente sul piano free: il database SQLite e le immagini caricate si perdono a ogni riavvio o ridistribuzione;
- il servizio va in pausa dopo 15 minuti senza traffico e impiega circa un minuto a ripartire;
- il piano always-on più piccolo (Starter, circa $7/mese, 0,5 CPU e 512 MB) [FONTE SECONDARIA, da confermare sulla pagina prezzi Render]. Il disco persistente costerebbe circa $0,25/GB/mese [FONTE SECONDARIA].

Processi periodici [REPO]: nessuno. Lo scheduler di Laravel è vuoto, la coda è `sync` (l'email d'ordine parte in modo sincrono), nessuna chiamata HTTP verso terzi dal server.

Disco [REPO + MISURATO]: database SQLite 180 KB; `public/` 8,5 MB; immagini dei piatti 388 KB (in `public/images`). L'immagine Docker costruita pesa 1,97 GB [MISURATO], perché include Node e i pacchetti di build: un'immagine multi-stadio ridurrebbe molto questo valore [STIMA].

### 1.3 Misure di Foodsy (PHP 8.0, container di prova, Docker Desktop Mac)

| Prova | RAM (Docker stats) | CPU | Note |
|---|---|---|---|
| Riposo, 6 campioni | 50 MiB | 0,01–0,02% | 7 processi |
| Dopo 200 richieste (8 in parallelo, rotte mescolate: `/api/types`, `/api/restaurantsTopRated`, `/api/restaurants/1`) | 152–166 MiB | 1,6% picco, poi 0,02% | 11 processi Apache |

Esito [MISURATO]: 200 risposte su 200 con HTTP 200. Latenza media circa 25 ms, un campione a circa 1 s (probabilmente il primo, da confermare). **Carico molto leggero**: nessun ordine, nessuna immagine, nessun pagamento, nessuna email. Non misura il pannello admin né caricamenti di immagini.

---

## 2. Piano di deploy già esistente per Foodsy: costi reali

Seguendo il piano attuale (`render.yaml` con `plan: free`):

| Voce | Costo | Commento |
|---|---|---|
| Servizio web free | €0 | Non funziona con la build attuale (PHP 8.2). Con PHP 8.0 e `DocumentRoot` corretti sarebbe possibile, ma: pausa dopo 15 minuti, nessun disco persistente. |
| Database SQLite | €0 | Non persistente sul piano free: ogni riavvio ricrea il database vuoto. |
| Immagini caricate | €0 | Stesso problema: persi al riavvio. |
| Email d'ordine (SMTP) | non stimato | Serve un provider SMTP. Quelli gratuiti hanno limiti: esclusi per la regola «niente gratuiti con limiti». |
| Pagamenti Braintree | non stimato | Il progetto usa solo la parte client; un account merchant reale va verificato. |

**Quanto spenderei davvero** seguendo il piano così com'è: zero euro, ma il sito non sarebbe affidabile (pausa, perdita dati) e non partirebbe con la build attuale. Per un risultato stabile servirebbe un'istanza a pagamento con disco persistente: Render Starter più disco, circa $7,25/mese [FONTE SECONDARIA, da confermare].

---

## 3. Chatbot Foodsy (futuro)

Stato [REPO]: nessun codice di chatbot, embedding, LLM o vettori nel repository. Tutto ciò che segue è **[IPOTESI]**, basato sulle indicazioni: nessun nuovo database o volume, nessun servizio esterno autonomo, componenti Python possibili.

Possibili modalità, con impatto stimato:

| Modalità | RAM aggiuntiva | CPU | Disco | Costo variabile |
|---|---|---|---|---|
| A. Recupero in PHP su tabelle esistenti (ricerca testuale o per tipo) | circa 10–50 MB [STIMA] | trascurabile | nessuno | nessuno |
| B. Embedding e generazione via API esterna (es. OpenAI), vettori in una colonna esistente | circa 50–100 MB per il recupero in PHP [STIMA] | trascurabile | pochi KB | pochi centesimi per conversazione [IPOTESI, prezzo da verificare] |
| C. Modello di embedding locale in Python (sentence-transformers) nello stesso server | 0,8–1,5 GB (PyTorch e modello) [STIMA] | 1–2 vCPU durante l'indicizzazione e le query | 1–2 GB per immagine Python [STIMA] | nessuno |
| D. Generazione locale (LLM sul server) | non fattibile su 2–8 GB [STIMA] | non fattibile | molti GB | nessuno |

Conclusione sul chatbot: **non è un processo leggero** se si sceglie C, perché porta un secondo runtime (Python) e un modello nella RAM. Con A o B l'impatto è trascurabile. Il dimensionamento va fatto solo quando si sceglie la modalità.

---

## 4. Configurazioni confrontate

Prezzi Hetzner [CONSOLE, IVA non indicata]: CPX02 €6,09 (1 vCPU, 1 GB, 20 GB); CPX12 €11,58 (1 vCPU, 2 GB, 40 GB); CPX22 €20,12 (2 vCPU, 4 GB, 80 GB); CPX32 €36,59 (4 vCPU, 8 GB, 160 GB). CAX (ARM) non ordinabili in console («Limited availability»).

### A. NetflixScout da solo

- **Minima funzionante**: 2 vCPU obbligatori (1 vCPU ha prodotto timeout misurati). RAM: servizi circa 1,1 GB + sistema e Docker circa 0,5–0,7 GB [STIMA] → circa 2 GB, senza margine. Hetzner: **CPX12 non regge la CPU** (1 vCPU). Minima funzionante realistica: CPX22.
- **Minima consigliata**: CPX22 (2 vCPU, 4 GB, 80 GB). Margine di circa 2 GB per picchi e crescita.
- **Costo**: CPX22 **€20,12/mese** (€241/anno) [CONSOLE]. Alternativa non verificata: OVH VPS-1 (2 vCPU, 4 GB, 40 GB) a circa €3,81 IVA esclusa [FONTE SECONDARIA, da verificare su ovhcloud.com]. Se confermato, costerebbe circa un quinto.
- Con la modalità on-demand del piano (sezione 11 del piano NetflixScout) il costo scende a pochi euro se il server resta acceso poche ore al mese.

### B. Foodsy da solo

- **Minima funzionante**: 1 GB di RAM (misurati circa 150 MB di applicazione, più sistema e Docker circa 0,5 GB) → **CPX02 €6,09/mese** [CONSOLE]. Margine stretto, con lo swap accettabile per una demo.
- **Minima consigliata**: 2 GB → **CPX12 €11,58/mese** [CONSOLE]. Margine per il database, le immagini e i picchi di Apache.
- **Con il chatbot**:
  - modalità A o B: CPX12 basta;
  - modalità C (Python con modello locale): CPX22 €20,12/mese [CONSOLE], perché serve 4 GB.
- Alternativa non verificata: Render Starter con disco, circa $7,25/mese [FONTE SECONDARIA], senza pausa ma con 0,5 CPU e 512 MB di RAM: sufficiente solo per la sola applicazione, non per il chatbot. Da confermare sulla pagina prezzi Render.

### C. NetflixScout e Foodsy su server separati

- **Combinazione meno costosa ma stabile**: CPX22 (NetflixScout) + CPX12 (Foodsy) = **€31,70/mese** (€380/anno) [CONSOLE]. Se Foodsy resta sulla minima funzionante CPX02: **€26,21/mese** (€314/anno), con margine ridotto.
- Con il chatbot modalità C su Foodsy: CPX22 + CPX22 = €40,24/mese.

### D. NetflixScout e Foodsy sullo stesso server

- **Configurazione minima che regge entrambi (senza chatbot locale)**: CPX22 (2 vCPU, 4 GB, 80 GB) [CONSOLE].
  - RAM: NetflixScout circa 1,1 GB + Foodsy circa 0,2 GB + sistema e Docker circa 0,7 GB = circa 2,0 GB su 4 GB. Margine circa 2 GB [STIMA].
  - CPU: 2 vCPU condivisi. NetflixScout ha bisogno di 2 vCPU sotto carico concorrente (misurato); Foodsy è leggero. Possibile contesa durante i picchi di `/ready` di NetflixScout; accettabile per una demo, non per carico sostenuto [STIMA].
  - Disco: circa 10–12 GB totali su 80 GB [STIMA].
  - **Costo: €20,12/mese** [CONSOLE]. Meno della combinazione separata.
- **Con il chatbot modalità C**: serve CPX32 (4 vCPU, 8 GB, 160 GB) a **€36,59/mese** [CONSOLE], perché il modello locale aggiunge circa 1–1,5 GB di RAM e CPU durante l'indicizzazione.
- Interferenze da tenere d'occhio: CPU durante il caricamento di Qdrant all'avvio (fino a 4 core occupati, misurato in passato), swap usato in caso di picchi, log che crescono su disco condiviso.

---

## 5. Confronto economico

Prezzi: Hetzner da console [CONSOLE, IVA non indicata; annuale = mensile × 12]. Le altre righe sono [FONTE SECONDARIA] e non verificate.

| Configurazione | Provider | Server | CPU totali | RAM totale | Disco | Costo mensile | Costo annuale | Costi aggiuntivi | Margine RAM residuo |
|---|---|---|---|---|---|---|---|---|---|
| A. NetflixScout | Hetzner | 1× CPX22 | 2 | 4 GB | 80 GB | €20,12 | €241 | IPv4 e backup non inclusi | circa 2,2 GB dopo sistema e Docker |
| A. NetflixScout (alternativa) | OVH | 1× VPS-1 | 2 | 4 GB | 40 GB | circa €3,81 IVA escl. | circa €46 | da verificare | come sopra |
| B. Foodsy minimo | Hetzner | 1× CPX02 | 1 | 1 GB | 20 GB | €6,09 | €73 | nessuno | circa 0,3 GB |
| B. Foodsy consigliato | Hetzner | 1× CPX12 | 1 | 2 GB | 40 GB | €11,58 | €139 | nessuno | circa 1,3 GB |
| B. Foodsy con chatbot modalità C | Hetzner | 1× CPX22 | 2 | 4 GB | 80 GB | €20,12 | €241 | nessuno | circa 2,5 GB |
| B. Foodsy piano attuale | Render free | servizio free | n.d. | n.d. | nessun disco | €0 | €0 | build attuale fallisce; dati persi al riavvio | n.d. |
| C. Separati, minimo | Hetzner | CPX22 + CPX02 | 3 | 5 GB | 100 GB | €26,21 | €314 | nessuno | circa 2,0 GB per il solo primo server |
| C. Separati, stabile | Hetzner | CPX22 + CPX12 | 3 | 6 GB | 120 GB | €31,70 | €380 | nessuno | circa 2,0 GB + 1,3 GB |
| C. Separati, con chatbot C | Hetzner | CPX22 + CPX22 | 4 | 8 GB | 160 GB | €40,24 | €483 | nessuno | circa 2,5 GB + 2,5 GB |
| D. Stesso server, minimo | Hetzner | 1× CPX22 | 2 | 4 GB | 80 GB | €20,12 | €241 | nessuno | circa 2,0 GB |
| D. Stesso server, con chatbot C | Hetzner | 1× CPX32 | 4 | 8 GB | 160 GB | €36,59 | €439 | nessuno | circa 5 GB |
| D. Stesso server, alternativa | Scaleway | 1× DEV1-M | 3 | 4 GB | n.d. | circa €14,5 | circa €174 | prezzi discordanti tra fonti | come D minimo |

Note sui prezzi:
- Il piano Foodsy attuale costa zero solo perché gratuito: non è una configurazione stabile né funzionante con la build attuale. Per confrontare con le altre righe bisogna pensare a Render Starter con disco (circa $7,25/mese, [FONTE SECONDARIA]).
- OVH e Scaleway sono ancora da verificare sul sito del provider: i valori trovati sono discordanti o riferiti ad altri anni.
- Il traffico è incluso in Hetzner e OVH; per Scaleway la banda non è inclusa nel prezzo letto.
- IVA: i prezzi Hetzner dello screenshot non dicono se sono con o senza IVA. Se fossero IVA inclusa, il netto sarebbe circa il 22% inferiore per un'azienda italiana, ma per un uso personale il conto è sempre sul lordo.

---

## 6. Raccomandazioni

### 6.1 Soluzione meno costosa per mantenere online entrambi i progetti, anche su server separati

**CPX22 (NetflixScout) + CPX02 (Foodsy): €26,21/mese.** Foodsy su 1 GB regge l'applicazione misurata con margine stretto. Compromessi: swap per i picchi, nessun margine per il chatbot, Foodsy è il primo a cadere sotto memoria. Se si vuole più margine per Foodsy, CPX12 costa €31,70 in totale.

### 6.2 Soluzione meno costosa per ospitare tutto su un unico server, compreso il chatbot

Due casi:
- **Senza chatbot locale o con chatbot via API (A o B)**: **CPX22 condiviso, €20,12/mese**. Compromessi: CPU condivisa, possibile contesa nei picchi di NetflixScout, un solo punto di guasto.
- **Con chatbot Python con modello locale (C)**: **CPX32, €36,59/mese**. Compromessi: costo più alto della soluzione separata con CPX22+CPX12 (€31,70), ma un solo server da gestire.

### 6.3 Soluzione con il miglior compromesso tra costo, stabilità e crescita

**CPX22 condiviso (€20,12/mese) con la modalità on-demand già prevista per NetflixScout** (sezione 11 del piano, da estendere a entrambi i progetti) oppure CPX22 sempre acceso se la stabilità conta più del costo.

Motivi: un server da 4 GB regge entrambi con margine, si gestisce un solo sistema, e il chatbot via API (modalità B) non richiede di cambiare macchina. Se il chatbot diventa locale, si passa a CPX32 con un'operazione di resize sul server esistente (da verificare: le regole di Hetzner per il ridimensionamento).

Compromessi: un solo server significa che un guasto o un aggiornamento fermano entrambi i progetti. Con la modalità on-demand, il primo visitatore attende circa 2–3 minuti (misura ancora da fare).

---

## 7. Prima di qualsiasi acquisto

Foodsy richiede interventi **prima** di qualunque deploy, indipendentemente dal server scelto. Sono correzioni al codice o alla configurazione, da decidere con il proprietario:
1. `Dockerfile`: passare a PHP 8.0 (o eliminare le deprecation notice di Laravel 7), impostare `DocumentRoot` su `public/`, aggiungere migrazione all'avvio.
2. Persistenza dei dati SQLite e delle immagini: su Render serve disco; su Hetzner il disco del server basta, con snapshot.
3. Email d'ordine: scegliere un provider SMTP con condizioni chiare.
4. URL fissi `http://127.0.0.1:8000` in `store.js` e `Payment.vue` (già noti nel loro `AGENTS.md`).

NetflixScout: nessun blocco tecnico. Restano le decisioni già nel piano (H0–H5, DNS, token).

---

## 8. Limiti di questa analisi

- Misure su Mac x86, non su ARM né su Hetzner. Valori assoluti non trasferibili, confronti relativi sì.
- Foodsy misurato con carico leggero: non misura immagini, pannello admin, ordini o email.
- Chatbot: nessuna misura, solo stime sulle modalità possibili.
- Prezzi OVH, Scaleway e Render: fonti secondarie, da verificare sui siti dei provider prima di decidere.
- Traffico e IPv4 aggiuntivi: non considerati nei totali.
- Costi di backup degli snapshot: non verificati.

---

## 9. Riferimenti

- Misure NetflixScout: `.claude/plans/ORACLE_RESOURCE_ANALYSIS.md`.
- Piano NetflixScout: `.claude/plans/GITHUB_ACTIONS_IMPLEMENTATION_PLAN.md`, sezione 11.
- Foodsy: `~/Desktop/deliveBoo` (`render.yaml`, `Dockerfile`, `build.sh`, `AGENTS.md`, `SETUP_LOCALE.md`). Nessun piano in `.claude/plans/`.
- Log delle build e delle misure: cartella scratch della sessione (`foodsy_build.log`, `foodsy_build80.log`, `foodsy_build80b.log`, `foodsy_load.txt`).
- Container di prova: `foodsy-eval` (fermato, non eliminato) e immagine `foodsy-eval:php80` (2 GB, da rimuovere quando non serve più).

---

## 10. Architettura on-demand con Volume persistente (aggiunta il 2026-12-06)

Stato: **progettazione, nessuna risorsa creata o collegata.** Ogni voce porta la sigla: [VERIFICATO] documentazione Hetzner letta; [CONSOLE] schermata Hetzner; [MISURATO]; [REPO]; [FONTE SECONDARIA]; [STIMA]; [IPOTESI]; [DA DECIDERE].

### 10.1 Stato attuale del server (console, 2026-12-06)

[CONSOLE] Server creato: nome `cpx22`, ID 179181232, hostname `ubuntu-4gb-hel1-1`, IPv4 `37.27.199.103`, Helsinki, 2 vCPU, 4 GB, 80 GB, Primary IP creata e assegnata, **un Volume collegato**, backup non chiari dalla schermata.

[MISURATO] Porta 22 aperta. La chiave `netflixscout_hetzner` non è autorizzata (`Permission denied (publickey,password)`). Il login con password è attivo.

Problemi da correggere prima di qualunque altra cosa:
1. **Il nome è `cpx22`**: lo script cerca `netflixscout`. Senza rinomina, `wake` creerebbe un secondo server.
2. **Login con password attivo su IP pubblico**, senza firewall visibile. Va risolto subito: firewall, chiave, password SSH disattivate.
3. **Volume collegato**, non previsto dal piano. Va identificato: da chi e quando, e se serve.
4. **Chiave SSH non installata** sul server: la soluzione più semplice è ricreare il server con la chiave selezionata (il server è vuoto).

### 10.2 Volume: fatti verificati

[VERIFICATO, docs.hetzner.com/cloud/volumes/faq e /overview, lette il 2026-12-06]
- Dimensione da 10 GB a 10 TB, in incrementi di 1 GB. **Si può solo aumentare**, mai ridurre. Dopo l'aumento il filesystem va esteso a mano (`resize2fs` per ext4, `xfs_growfs` per xfs).
- Disponibile in tutte le location, tra cui Helsinki. Deve stare nella stessa location del server.
- Un solo server alla volta. Fino a 16 Volumi per server.
- Modalità **automatica** (Hetzner formatta e monta in `/mnt/HC_Volume_<id>`) o **manuale** (nessuna formattazione né montaggio: lo fa chi configura).
- Clonazione non disponibile dalla console (si copia a mano con `dd` o `rsync` su un altro Volume).
- Limiti: IOPS sostenuti fino a 5000, burst 7500; throughput sostenuto fino a 200 MB/s, burst 300 MB/s.
- Fatturazione oraria con tetto mensile.
- **Nessun backup né snapshot per i Volumi.** Backup e snapshot del server non includono i Volumi collegati. Ogni blocco è replicato su tre server fisici, ma questo non protegge da cancellazione o errori logici.

[NON INDICATO nella documentazione letta]: se il server si può eliminare con il Volume collegato; se i dati restano dopo l'eliminazione del server; il formato del parametro di formattazione alla creazione; il percorso `/dev/disk/by-id/scsi-0HC_Volume_<id>`; il prezzo al GB (la pagina prezzi non si è potuta leggere). **Da testare con un Volume usa-e-getta, solo con autorizzazione.**

### 10.3 Prezzi

- Primary IPv4: **€0,50/mese** netto IVA [VERIFICATO nella pagina ufficiale IPv4 pricing, letta tramite ricerca, non direttamente]. Una fonte secondaria dice che il costo si applica anche con IP non collegata: da confermare.
- Volume: **€0,0572/GB/mese** [FONTE SECONDARIA, aggiornato all'aprile 2026, prima dell'aumento di giugno: potrebbe essere superato]. Per 20 GB: circa **€1,14/mese**. Da confermare sulla pagina prezzi Hetzner Block Storage.
- Snapshot: prezzo non indicato nella documentazione; non stimato.
- CPX22: **€0,032/h** e tetto **€20,12/mese** [CONSOLE]. Con fatturazione oraria si paga solo il tempo in cui esiste.
- Traffico: 20 TB incluso [CONSOLE].
- Backup automatici del server: disattivati (costo non verificato).
- Landing e Worker di Cloudflare: non verificati (piano gratuito, limiti da leggere prima di contare su di esso).

### 10.4 Dimensione consigliata del Volume

[MISURATO] Dati reali sul Mac (volume Docker `netflixscout_qdrant_storage`, lettura in sola lettura):
- `wikipedia_films_it_v3` 536 MB e `wikipedia_series_it_v1` 1018 MB: **1,55 GB usati**.
- `netflix_scout` 597 MB, `wikipedia_films_it` 668 MB, `wikipedia_films_it_v2` 696 MB: **circa 1,96 GB non letti dall'app**.
- Totale storage Qdrant: 3,4 GB. Qdrant gira come root nel container (`uid=0`).

[REPO] `cinema.v4.candidate6.sqlite3`: 1,07 GB, letto in sola lettura dal backend (uid 10001 `netflixscout`).

[REPO] Foodsy: database SQLite fuori dal repository (`database/database.sqlite`, da creare), immagini caricate in `storage/app/public` (disco predefinito `public`), con `storage:link`. Il repository non contiene i dati di produzione.

Proposta: **Volume da 20 GB** [STIMA]. Contenuto stimato: Qdrant intero 3,4 GB + cinema 1,07 GB + Foodsy e immagini meno di 0,5 GB = circa 5 GB, con margine per copie temporanee e crescita. Si può aumentare in seguito, non ridurre: partire con 20 GB non blocca nulla. Costo: circa €1,14/mese.

**Decisione: copiare l'intero storage Qdrant, senza togliere le collezioni inutilizzate.** Motivo: togliere collezioni dai metadati di Qdrant (`raft_state.json`, alias) senza strumenti dedicati rischia di rendere il database non avviabile. I 2 GB in più costano circa €0,11/mese. Le collezioni non lette restano dati locali, come già deciso.

### 10.5 Architettura proposta

```
Server CPX22 (ricreabile, senza dati)           Volume 20 GB (persistente, Helsinki)
  Ubuntu 24.04 x86                                /mnt/netflixscout-data  (montaggio manuale, fstab nofail, UUID)
  Docker + immagini in cache (snapshot del SO)      qdrant/storage/      -> /srv/netflixscout/qdrant_storage (symlink)
  stack NetflixScout (compose invariato)            cinema/cinema.v4.candidate6.sqlite3 -> /srv/netflixscout/data/
  Foodsy (compose da scrivere, dopo le correzioni)  foodsy/database.sqlite
  Caddy                                             foodsy/storage/app/public/
```

Scelte:
- **Montaggio manuale**, non automatico: nessuna formattazione da parte di Hetzner. Il primo `mkfs` lo esegue una persona, una volta, con un comando esplicito; lo script rifiuta di formattare un Volume che ha già un filesystem (`blkid` vuoto è l'unica condizione).
- **Montaggio per UUID** in `/etc/fstab` con `nofail`: se il Volume non c'è, il server parte lo stesso e lo script di avvio se ne accorge.
- **Symlink** da `/srv/netflixscout/...` verso il Volume: `docker-compose.prod.yml` resta invariato. Da verificare che i bind mount seguano i symlink (previsto da Docker, da provare).
- **Permessi**: `qdrant` gira come root (nessun problema di proprietà); il backend legge il database cinema come uid 10001 in sola lettura, quindi il file deve essere leggibile (0644); Foodsy su `php:8.0-apache` gira come `www-data` (uid 33 di default, da verificare nell'immagine): la sua directory va di proprietà di 33 solo per i percorsi scrivibili.
- **Snapshot del solo sistema operativo**, con Docker e le immagini in cache: lo snapshot non contiene i Volumi, quindi non porta dati. Va rifatto quando cambia il sistema o le immagini di base, non a ogni deploy.

### 10.6 Sicurezza e backup dei dati

- Firewall Hetzner: TCP 22 solo dal tuo IP `/32`; TCP 80 e 443 da ovunque. Nessun'altra porta.
- Qdrant (6333) e backend (8000) non pubblicati: nel compose di produzione lo è solo Caddy. Foodsy non deve pubblicare il database.
- SSH: accesso con chiave, password disattivate, utente di deploy non root (`DEPLOY_USER`).
- Token Hetzner con permessi Read & Write, solo nel Mac o nel Worker, mai nel browser.

**Backup dei dati (decisione da prendere):** il Volume non ha backup. Per NetflixScout i dati hanno già una copia sul Mac (pipeline, build, volume Docker locale), quindi la perdita sul Volume si recupera ricopiando, con costo di tempo e, per gli embedding, di circa 8 USD (`docs/REBUILD.md`). Per **Foodsy** i dati sono reali (ordini, ristoratori, immagini) e non hanno altra copia. Proposta: copia periodica del database Foodsy e delle immagini verso il Mac via SSH, quando il server è acceso, e prima di ogni spegnimento. Alternativa: un secondo Volume (circa €1,14/mese) o Object Storage (non valutato).

### 10.7 Ciclo di vita on-demand (procedura da implementare, non eseguita)

**Spegnimento (sleep)**, nell'ordine:
1. Verificare che non ci siano chat in corso. Il backend non espone oggi uno stato di occupazione: da aggiungere o da ricavare dai log di Caddy. [DA DECIDERE]
2. Fermare in ordine: frontend, backend, Foodsy (smettono di scrivere), poi Qdrant con `docker stop -t 60` (tempo per scaricare su disco).
3. Copia di sicurezza dei dati Foodsy verso il Mac (vedi 10.6).
4. `sync` e smontaggio del Volume (`umount`).
5. Scollegamento del Volume via API Hetzner, attendere l'azione completata. Anche se la documentazione non dice se serve, lo facciamo esplicitamente.
6. Eliminazione del server via API. Il Volume deve risultare scollegato e intatto.

**Accensione (wake)**, con un lock per evitare creazioni doppie:
1. Se il server esiste già (o è in avvio), non crearne un altro: restituire lo stato.
2. Creare il server dallo snapshot del sistema, con Primary IP e firewall. Nessun Volume al momento della creazione.
3. Collegare il Volume (`automount` disattivato). Attendere che compaia sul sistema (`lsblk -So NAME,MODEL,SERIAL`: MODEL `Volume`, SERIAL = ID del Volume in console).
4. Verificare con `blkid` che il Volume abbia già il filesystem atteso. Se non c'è, **fermarsi**: non formattare mai in automatico.
5. Montare per UUID; controllare che i percorsi attesi esistano.
6. `docker compose up -d` per NetflixScout e Foodsy.
7. Attendere `/api/ready` (NetflixScout) e la risposta di Foodsy. Il server è pronto solo dopo questi controlli, non dopo l'assegnazione dell'IP.

**Errori:** se un passo fallisce dopo la creazione del server, si tenta lo smontaggio e lo scollegamento del Volume, poi si elimina il server e si segnala. Il Volume non viene mai eliminato automaticamente. Timeout e retry sono da fissare per ogni API call.

**Concorrenza:** un solo lock per tutto il ciclo (accensione, spegnimento, snapshot). Il Worker deve rispondere subito ai visitatori successivi con «in avvio», senza avviare un'altra creazione.

### 10.8 Costo mensile

Per un CPX22 e un Volume da 20 GB, con IP:

| Voce | Costo | Stato |
|---|---|---|
| Volume 20 GB, sempre fatturato | circa €1,14 | [FONTE SECONDARIA] |
| Primary IP | €0,50 | [VERIFICATO, IPv4 pricing] |
| CPX22 sempre acceso | €20,12 (+ fino a €0,032/h) | [CONSOLE] |
| CPX22 on-demand: 10 ore al mese | circa €0,32 | [STIMA] |
| CPX22 on-demand: 100 ore al mese | circa €3,20 | [STIMA] |
| Snapshot del sistema | non noto | [DA VERIFICARE] |
| Landing, Worker | non noto | [DA VERIFICARE] |
| OpenAI (chat, chatbot Foodsy) | variabile | [IPOTESI, da limitare con budget] |

Totali [STIMA]:
- **Sempre acceso**: circa €21,76/mese (€261/anno).
- **On-demand con 10–100 ore al mese**: Volume €1,14 + IP €0,50 = €1,64 fissi, più le ore di CPX22. Totale circa **€1,96/mese con 10 ore** e circa **€4,84/mese con 100 ore**, esclusi snapshot e Worker non ancora verificati.
- Alternativa non verificata: OVH VPS-1 (2 vCPU, 4 GB) circa €3,81 IVA esclusa [FONTE SECONDARIA], sempre acceso, senza la parte on-demand. Non confrontabile finché non si verifica la sua disponibilità e il suo prezzo sul sito del provider.

### 10.9 Checklist operativa (da eseguire nell'ordine, con autorizzazione)

1. [ ] Decidere cosa fare del server `cpx22` attuale: eliminarlo e ricrearlo con chiave, firewall e nome `netflixscout` (consigliato). Prima di eliminare, verificare il Volume collegato.
2. [ ] Creare il firewall Hetzner (22 dal tuo IP, 80 e 443).
3. [ ] Creare la chiave SSH sul server (già esistente sul Mac: `netflixscout_hetzner`).
4. [ ] Creare il Volume da 20 GB a Helsinki, modalità manuale, senza formattazione. Nessun collegamento ancora.
5. [ ] Test usa-e-getta (costo minimo, autorizzato): collegare, formattare, smontare, scollegare, eliminare un server di prova, ricollegare il Volume a un altro server e verificare che i dati restino. È il test che risolve i punti non verificati di 10.2.
6. [ ] Copia dello storage Qdrant con il container fermo, poi verifica di dimensione e checksum; avvio di Qdrant su quella copia e controllo delle collezioni con `/collections`. **Solo dopo aver deciso quale copia è autorevole** (O6 del piano).
7. [ ] Copia del database cinema (sola lettura) e di Foodsy quando Foodsy è pronto.
8. [ ] Snapshot del sistema con Docker e le immagini in cache.
9. [ ] Prova di spegnimento e accensione (misura del tempo fino a `/api/ready`).
10. [ ] Solo dopo: Worker, landing, pulsante «in avvio».

Non è ancora possibile creare la procedura completa negli script: lo script `hetzner_ondemand.sh` va esteso con collegamento, smontaggio, montaggio e verifica del Volume. Questa estensione è prevista, ma richiede il test del punto 5 per essere scritta correttamente.

### 10.10 Foodsy: stato e dipendenze

- Il `Dockerfile` attuale (PHP 8.2) non si costruisce; con PHP 8.0 la build riesce ma serve `DocumentRoot` su `public/` e una migrazione all'avvio. Questi punti vanno corretti nel repository di Foodsy, prima di qualunque deploy. [DA DECIDERE, con il proprietario di Foodsy]
- Il chatbot non esiste ancora nel codice. Le decisioni dell'utente (sola lettura sul database Foodsy, nessun database nuovo, nessun modello locale, API esterna) sono registrate come vincoli. Non si aggiungono servizi o volumi finché non esiste una necessità misurata.
- Sullo stesso server, Foodsy e NetflixScout condividono CPU e RAM (misure in 1.3 e 4). Con il chatbot via API il margine resta circa 2 GB su 4 GB [STIMA].

### 10.11 Problemi aperti

1. Comportamento della cancellazione del server con Volume collegato (non indicato dalla documentazione): da testare.
2. Persistenza dei dati dopo la cancellazione del server (non indicata): da testare.
3. Percorso `/dev/disk/by-id/scsi-0HC_Volume_<id>` e uso di `lsblk` per riconoscere il Volume: da testare.
4. Prezzo del Volume: solo fonte secondaria, possibilmente superata.
5. Copia Qdrant autorevole (O6 del piano).
6. Rilevamento delle chat in corso per lo spegnimento sicuro.
7. Backup dei dati Foodsy: scelta da fare (Mac, secondo Volume, Object Storage).
8. Limiti del piano gratuito di Cloudflare per Worker e Pages: da verificare.
9. Correzioni a Foodsy (PHP, DocumentRoot, migrazioni).
10. Il Volume già collegato al server `cpx22`: origine e costo da chiarire.
