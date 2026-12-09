# NetflixScout — archivio delle chat (contratto per il frontend)

**Stato: implementato** (2026-12-08). Test offline: `tests/test_archive_store.py` e `tests/web_api/test_web_api_archive.py`.
Il contratto della chat in tempo reale (`POST …/messages`, eventi SSE) non cambia: vedi `chat_stream.md`. Questo file
aggiunge l'archivio e la ripresa di una chat.

Progetto demo: l'archivio è **unico e condiviso** (nessun utente, nessuna autenticazione). Chiunque usi il sito vede
le chat archiviate da chiunque altro. È una scelta esplicita del proprietario.

## 0. Idea in breve

- Ogni turno completato viene archiviato in SQLite (solo testo). Il limite è **50 chat**: alla cinquantunesima si
  cancella la più vecchia (per `updated_at`).
- Riaprire una chat archiviata **continua la stessa chat**, come in ChatGPT: stesso id, stessa storia, i nuovi turni
  si aggiungono in fondo. Non si crea nessuna chat nuova né un nuovo id.
- L'archivio conserva lo storico originale; la conversazione viva ne è una copia operativa che può essere ricostruita
  dall'archivio quando la memoria del server non la contiene più (riavvio, scadenza, eviction).

## 1. Decisioni

| Tema | Scelta |
|---|---|
| Limite | **50 chat in totale**. Dopo ogni turno archiviato, se le chat sono più di 50, si cancellano le meno recenti per `updated_at` fino a 50. Il limite è `WEB_API_ARCHIVE_MAX_CHATS` (default 50). |
| Proprietario | Nessuno. Niente `X-Client-Id`, niente utenti. |
| Id di una chat | **È il `conversation_id` esistente**: 32 caratteri esadecimali (UUID senza trattini). Vedi §8 per perché non un numero. |
| Cosa si archivia | Per ogni turno: il testo della domanda (`turn.query`) e il testo della risposta finale (`turn.answer`, senza spazi iniziali e finali). Niente step, liste, fonti, preferenze, token, tempi. |
| Quali turni | Solo i turni che entrano nella cronologia. Un messaggio **bloccato** (fuori tema) o un turno **fallito** non si archiviano: è la regola già in vigore per la storia. |
| Fonte dei dati | La trascrizione **grezza** della conversazione (`transcript`, nuovo, interno al server), mai la storia viva: la compattazione la riassume e lo storico va conservato intero. |
| Titolo | Primi 80 caratteri della prima domanda, senza spazi multipli. Nessuna chiamata al modello. |
| Ripresa | `POST /archive/chats/{id}/resume` riporta in memoria la conversazione con **lo stesso id**, con tutta la storia. Idempotente. |
| Dopo la ripresa | Si continua con `POST /conversations/{id}/messages` come sempre. I turni nuovi si aggiungono alla stessa chat archiviata. |
| Errore di scrittura | Va nel log (`web_api.archive`) e il turno non fallisce: la risposta è già stata mostrata. Quel turno manca dall'archivio. |
| Lunghezza | Nessun limite di turni per chat. La dimensione della storia è governata dalla compattazione già esistente. |

## 2. Variabili d'ambiente (lato server)

| Variabile | Default | Significato |
|---|---|---|
| `WEB_API_ARCHIVE_PATH` | `data/archive.sqlite3` | file SQLite dell'archivio (fuori da git; nel compose di produzione su volume) |
| `WEB_API_ARCHIVE_MAX_CHATS` | `50` | chat archiviate in totale |

## 3. Endpoint

| Metodo e percorso | Scopo | Risposta |
|---|---|---|
| `GET /archive/chats` | elenco delle chat archiviate, dalla più recente | `200 {"chats": [ChatSummary], "max_chats": 50}` |
| `GET /archive/chats/{chat_id}` | una chat con tutti i suoi messaggi (senza riprenderla) | `200 ChatDetail` |
| `POST /archive/chats/{chat_id}/resume` | riporta in memoria la chat con lo stesso id, pronta a ricevere messaggi | `200` se era già viva, `201` se è stata ricaricata: `ConversationResumed` |
| `DELETE /archive/chats/{chat_id}` | cancella la chat dall'archivio e dalla memoria viva | `204` |

Invariati: `POST /conversations` (apre una chat **nuova**, senza archivio), `POST /conversations/{id}/messages`,
`GET /conversations/{id}`, `DELETE /conversations/{id}`.

### 3.1 `GET /archive/chats`

```json
{
  "chats": [
    {
      "chat_id": "e2c6b0d7663e4af6a8061e24d0e6a544",
      "title": "Film di fantascienza anni 70 con finale aperto",
      "created_at": "2026-12-07T18:02:11+00:00",
      "updated_at": "2026-12-07T18:09:40+00:00",
      "turns": 3,
      "live": false
    }
  ],
  "max_chats": 50
}
```

- `turns` = numero di domande dell'utente.
- `live` = `true` se la conversazione è in memoria del server (si può inviare subito un messaggio).
- Ordine: `updated_at` decrescente. Al massimo 50 voci, niente paginazione.
- Lista vuota: `{"chats": [], "max_chats": 50}` (non è un errore).

### 3.2 `GET /archive/chats/{chat_id}`

```json
{
  "chat_id": "e2c6b0d7663e4af6a8061e24d0e6a544",
  "title": "Film di fantascienza anni 70 con finale aperto",
  "created_at": "2026-12-07T18:02:11+00:00",
  "updated_at": "2026-12-07T18:09:40+00:00",
  "turns": 2,
  "live": false,
  "messages": [
    {"seq": 1, "role": "user", "content": "Consigliami un film di fantascienza degli anni 70", "created_at": "2026-12-07T18:02:11+00:00"},
    {"seq": 2, "role": "assistant", "content": "Ti consiglio Solaris (Tarkovskij, 1972)…", "created_at": "2026-12-07T18:02:19+00:00", "interrupted": false}
  ]
}
```

- `messages` in ordine di `seq` crescente, a coppie `user` / `assistant`. `role` ha solo questi due valori. `interrupted` (bool, solo significativo per `assistant`) è `true` se l'utente ha premuto Stop: `content` è la risposta parziale (può essere vuoto, e allora la risposta non va mostrata).
- `404 archive_chat_not_found` se l'id non esiste.

### 3.3 `POST /archive/chats/{chat_id}/resume`

Nessun body.

- **Se la chat è già viva**: `200`, nessun cambiamento (la memoria non si resetta, un turno in corso resta in corso).
- **Se non è viva** (riavvio del server, memoria scaduta, eviction): la ricarica dall'archivio con lo **stesso id** e
  la storia intera. `201`.
- `404 archive_chat_not_found` se l'id non esiste nell'archivio.

```json
{
  "conversation_id": "e2c6b0d7663e4af6a8061e24d0e6a544",
  "turns_completed": 2,
  "resumed": true
}
```

- `resumed` = `false` se era già viva, `true` se è stata ricaricata.
- La ripresa non cambia `updated_at` né il titolo: si cambia solo quando arriva un turno nuovo.

### 3.4 `DELETE /archive/chats/{chat_id}`

- Cancella messaggi e riga dall'archivio e, se la chat è viva, la rimuove anche dalla memoria. Così non può tornare
  con il turno successivo.
- Se la chat è viva con un turno **in corso**: `409 turn_in_progress`, nulla cancellato.
- `204` a cancellazione avvenuta; `404 archive_chat_not_found` se non esiste.

## 4. Flusso per il frontend

```
apertura della lista:     GET /archive/chats                       → barra laterale
apertura di una chat:     GET /archive/chats/{id}                  → mostra i messaggi
continuare la chat:       POST /archive/chats/{id}/resume          (idempotente: chiamarla sempre prima di inviare)
                          POST /conversations/{id}/messages {"content": "…"}   (stream SSE invariato)
nuova chat:               POST /conversations                      → nuovo id, comparirà in archivio dopo il primo turno
cancellare:               DELETE /archive/chats/{id}
```

Il frontend **deve** chiamare `resume` prima di inviare su una chat presa dall'archivio: dopo un riavvio del server o
una scadenza, `POST …/messages` risponde `404 conversation_not_found` finché la chat non è stata riaperta. Il
frontend può anche usare `live` dalla lista per saltare la chiamata, ma `resume` è idempotente e il caso più sicuro
è chiamarla sempre.

Una nuova chat aperta con `POST /conversations` ottiene un id nuovo; il suo primo turno completato la crea
nell'archivio con quell'id.

## 5. Errori (sempre `{"error": {"code", "message"}}`)

| Stato | `code` | Quando |
|---|---|---|
| 404 | `archive_chat_not_found` | id non presente nell'archivio (in lettura, ripresa, cancellazione) |
| 404 | `conversation_not_found` | già esistente: conversazione non viva (scaduta, riavvio o mai riaperta con `resume`) |
| 409 | `turn_in_progress` | già esistente, anche per `DELETE /archive/chats/{id}` se c'è un turno in corso |
| 422 | `invalid_request` | id con forma non valida (non 32 caratteri esadecimali) |

Errori dentro lo stream: invariati (evento `error`, vedi `chat_stream.md`). Un errore di archiviazione non produce
nessun evento: resta nel log.

## 6. Modelli (riassunto)

- `ChatSummary`: `chat_id` (32 hex), `title` (≤ 80), `created_at`, `updated_at` (ISO 8601 UTC), `turns` (int ≥ 0),
  `live` (bool).
- `ChatDetail`: `ChatSummary` più `messages` (array di `{seq, role, content, created_at}`, `content` non vuoto).
- `ConversationResumed`: `conversation_id`, `turns_completed`, `resumed` (bool).

Nessun campo interno (id di turno, token, tempi, fonti, la trascrizione grezza) esce dall'API.

## 7. Limiti e attenzione

- **Archivio condiviso.** Chiunque vede le chat di chiunque, per scelta del proprietario. Nel contratto non c'è
  alcun controllo di accesso: su un progetto pubblico le chat personali di altri sono leggibili da tutti.
- **Il seed non contiene i dati dei tool.** Le risposte archiviate sono testo: i risultati TMDb, RAG o SQL che le
  avevano prodotte non sono salvati. Una domanda nuova su una chat ripresa rivede i dati solo se l'utente li chiede
  di nuovo.
- **Costo di una chat lunga.** Alla prima domanda dopo la ripresa, la storia intera passa al modello (con la
  compattazione oltre 12 messaggi, come oggi). Il costo cresce con la lunghezza.
- **Eviction e turno in corso.** Se la chat più vecchia è viva con un turno in corso e viene cancellata dal limite
  di 50, il turno finisce e la riscrive come la più recente: nell'archivio possono esserci 51 chat per un istante,
  poi il taglio riporta a 50 eliminando un'altra chat, la più vecchia in quel momento. Raro con un solo utente.
- **Testo non trusted.** Il contenuto archiviato è testo di utente e modello: va mostrato come testo, mai come HTML.

## 8. Alternative scartate

- **Id numerici (interi progressivi)**: più leggeri da scrivere a mano, ma l'id deve restare lo stesso dopo un riavvio
  e tra memoria viva e archivio. Oggi le conversazioni vive hanno già id esadecimali: passare a numeri significherebbe
  cambiare lo schema degli id e aggiungere un contatore persistente, senza beneficio per il progetto. Se un giorno si
  scala a più utenti, l'UUID è già pronto.
- **Fork alla ripresa** (chat nuova con storia copiata): scartato per richiesta esplicita (modello A). Avrebbe
  prodotto più chat per la stessa conversazione e sarebbe sparito il filo.
- **`seed_from_archive` su `POST /conversations`** o un campo `archive_chat_id` su ogni messaggio: scartati. Il
  primo crea una chat diversa; il secondo obbligherebbe a sostituire la storia viva a metà chat. La ripresa esplicita
  con `resume` è più chiara.
- **Scrivere l'archivio dal frontend**: scartato. Il frontend può mostrare un testo diverso da quello salvato; il
  backend è l'unica fonte.
- **Titolo generato dal modello**: rinviato. Il campo `title` esiste già e si può riempire dopo senza cambiare il
  contratto.
- **Ricerca nelle chat archiviate**: fuori da questa versione. Con 50 chat un filtro lato client basta.

## 9. Implementazione

| File | Ruolo |
|---|---|
| `web_api/archive/store.py` | SQLite (`archived_chats`, `archived_messages`, WAL, cascata): `save` (chat + messaggi mancanti + taglio a `max_chats`, una transazione), `list_chats`, `get_chat`, `delete`. Funzioni pure `make_title` e `count_turns`. |
| `web_api/archive/service.py` | `resume_chat` (stesso id, storia intera, idempotente), `delete_chat` (archivio e memoria; 409 se il turno è in corso), `archive_turn` (scrittura a fine turno; errori solo nel log). |
| `web_api/conversations/store.py` | `Conversation.transcript`: trascrizione grezza, mai compattata. `finish_turn(..., exchange)` la aggiorna solo se il turno entra nella cronologia; restituisce se è stata committata. |
| `web_api/streaming/runner.py` | Dopo `finish_turn`, se committato e non bloccato, scrive l'archivio; poi chiude lo stream. |
| `web_api/routes/archive.py` | Le quattro rotte, `async` (girano nel loop, come lo store). |
| `web_api/schemas/archive.py` | I modelli della sezione 6. |
| `web_api/settings.py` | `WEB_API_ARCHIVE_PATH` (default `data/archive.sqlite3`), `WEB_API_ARCHIVE_MAX_CHATS` (default 50). |
| `web_api/routes/errors.py` | `archive_chat_not_found` (404). |

Il file SQLite sta in `data/`, ignorato da git. I test usano un file temporaneo per client, mai quello di `data/`.
