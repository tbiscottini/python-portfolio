# Skyscanner Flight Deal Tracker

Scraper che monitora periodicamente i prezzi dei voli su Skyscanner (ricerca "everywhere" + città per paese), li storicizza in un database SQLite e invia un alert Telegram quando un prezzo scende sotto una soglia statistica (percentile su una finestra mobile) o un tetto assoluto.

## Come funziona
1. `main.py` orchestrazione uno scan completo: carica la sessione (`session_provider.py`), interroga l'API di Skyscanner (`skyscanner_client.py`) ed estrae le osservazioni di prezzo (`parser.py`).
2. `deals.py` valuta ogni osservazione rispetto alla baseline storica (percentile mobile + soglia assoluta) **prima** di inserirla nel DB, per evitare che la baseline si contamini con se stessa.
3. `db.py` persiste rotte, osservazioni e la coda LRU dei paesi scansionati (SQLAlchemy + SQLite).
4. `notifier.py` invia gli alert (e gli avvisi di sessione scaduta / richieste bloccate) su Telegram.
5. Pensato per essere lanciato periodicamente (cron / Task Scheduler); un lockfile con recovery dello stale-lock evita run sovrapposti.

## Design notevoli
- **Budget di richieste pre-flight**: `main.py` rifiuta di partire se `max_requests_per_run` non copre il piano di scan configurato, per non rischiare di finire a metà run.
- **Sessione statica con TTL, niente login automatico**: se la sessione risulta scaduta o le richieste vengono rifiutate, lo scraper si ferma e notifica invece di ritentare alla cieca.
- **Rate limiting e backoff**: richieste distanziate con jitter e retry con backoff esponenziale, per restare entro un volume di traffico ragionevole.
- **Watchlist paesi a rotazione**: in modalità `all` copre tutti i paesi rilevati a batch, storicizzati in una coda LRU nel DB, per restare sotto il rate limit.

## Nota
Progetto didattico/personale per uso individuale (monitoraggio dei propri viaggi), non un servizio o prodotto distribuito. Non vengono ridistribuiti dati di terzi; il repository contiene solo codice e file di esempio, nessun dato raccolto.

## Schema dati
Append-only su SQLite (SQLAlchemy Core), prezzi in centesimi (int) e timestamp in epoch-ms per evitare le trappole di ordinamento delle stringhe ISO8601:
- `scans` — metadata di ogni esecuzione (per distinguere "nessuna offerta" da "scan fallito/bloccato").
- `routes` — anagrafica origine→destinazione.
- `price_observations` — una riga per ogni prezzo osservato per scan (storico completo, non solo l'ultimo valore).
- `alerts_sent` — dedup/cooldown delle notifiche già inviate.

Query di esempio, prezzo minimo osservato per rotta negli ultimi 30 giorni:
```sql
SELECT r.dest_name, MIN(o.price_minor) / 100.0 AS min_price_eur
FROM price_observations o
JOIN routes r ON r.route_id = o.route_id
WHERE o.observed_at_ms >= (strftime('%s','now') - 30*86400) * 1000
GROUP BY r.dest_name
ORDER BY min_price_eur ASC;
```

## Prerequisiti
```bash
pip install -r requirements.txt
```

## Configurazione ed esecuzione
1. Copia `.env.example` in `.env` e compila (token bot Telegram, chat id).
2. Copia `config.example.yaml` in `config.yaml` e personalizza (paesi da monitorare, soglie di alert, limiti di rete). **Nessun segreto va qui.**
3. Copia `session.example.json` in `session.json` con una sessione valida esportata dal browser.
4. Esegui:
   ```bash
   python main.py
   ```

**Tecnologie:** Python, SQLAlchemy/SQLite, requests, Telegram Bot API, PyYAML.
