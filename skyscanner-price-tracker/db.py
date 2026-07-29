"""Repository layer sul DB storico prezzi.

Schema (vedi revisioni advisor):
- scans: metadata di ogni esecuzione di scan (per distinguere "nessuna offerta"
  da "scan fallito/bloccato").
- routes: anagrafica origine->destinazione.
- price_observations: una riga per ogni prezzo osservato in ogni scan (append-only).
- alerts_sent: dedup/cooldown delle notifiche gia' inviate (chiave include is_direct).

Prezzi sempre in centesimi (interi), mai float. Timestamp sempre epoch-ms UTC
(intero): evita le trappole di ordinamento lessicografico delle stringhe ISO8601
quando la parte frazionaria dei microsecondi e' assente (bug segnalato in review).

Incapsulato dietro funzioni: nessuna query SQL sparsa nel resto del progetto,
cosi' lo swap SQLite -> Postgres richiede di toccare solo questo modulo.
"""
from __future__ import annotations

import json
import time

from sqlalchemy import (
    BigInteger,
    Column,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    and_,
    create_engine,
    event,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine

metadata = MetaData()

scans = Table(
    "scans",
    metadata,
    Column("scan_id", Integer, primary_key=True, autoincrement=True),
    Column("origin_entity", String, nullable=False),
    Column("month", String, nullable=False),  # 'YYYY-MM'
    Column("scan_kind", String, nullable=False),  # 'everywhere' | 'country'
    Column("market", String, nullable=False),
    Column("locale", String, nullable=False),
    Column("currency", String, nullable=False),
    Column("started_at_ms", BigInteger, nullable=False),
    Column("status", String, nullable=False),  # ok | px_blocked | empty | exception
    Column("http_status", Integer, nullable=True),
    Column("num_results", Integer, nullable=True),
    Column("error_message", Text, nullable=True),
)

routes = Table(
    "routes",
    metadata,
    Column("route_id", Integer, primary_key=True, autoincrement=True),
    Column("origin_entity", String, nullable=False),
    Column("dest_entity", String, nullable=False),
    Column("dest_name", String, nullable=False),
    Column("dest_sky_code", String, nullable=False),
    Column("dest_type", String, nullable=False),
    UniqueConstraint("origin_entity", "dest_entity", name="uq_route"),
)

price_observations = Table(
    "price_observations",
    metadata,
    Column("obs_id", Integer, primary_key=True, autoincrement=True),
    Column("scan_id", Integer, nullable=False),
    Column("route_id", Integer, nullable=False),
    Column("month", String, nullable=False),
    Column("price_minor", Integer, nullable=False),  # centesimi
    Column("currency", String, nullable=False),
    Column("is_direct", Integer, nullable=True),  # 0/1/NULL ("sconosciuto")
    Column("observed_at_ms", BigInteger, nullable=False),
    Column("raw_json", Text, nullable=False),
    Column("hotel_price_minor", Integer, nullable=True),  # centesimi; NULL se assente/non parsabile
)
Index(
    "ix_obs_lookup",
    price_observations.c.route_id,
    price_observations.c.month,
    price_observations.c.is_direct,
    price_observations.c.observed_at_ms,
)

countries = Table(
    "countries",
    metadata,
    # entity_id di Skyscanner per il paese (Nation): stesso namespace usato in
    # routes.dest_entity, validato manualmente contro un payload reale (Italia
    # -> 29475393, coerente col config.yaml esistente).
    Column("entity_id", String, primary_key=True),
    Column("name", String, nullable=False),
    Column("sky_code", String, nullable=True),
    # 0 = mai scansionato: cosi' i paesi appena scoperti dall'everywhere finiscono
    # in cima alla coda LRU (ORDER BY last_scanned_ms ASC) al prossimo run,
    # senza bisogno di un cursore/indice separato da mantenere in sync.
    Column("last_scanned_ms", BigInteger, nullable=False, server_default="0"),
    # Deprioritizza i paesi che tornano ripetutamente senza citta' (nessun volo
    # disponibile da questa origine): evita di sprecare budget/richieste ogni
    # ciclo su vicoli ciechi noti (segnalato in review).
    Column("consecutive_empty_count", Integer, nullable=False, server_default="0"),
)

alerts_sent = Table(
    "alerts_sent",
    metadata,
    Column("alert_id", Integer, primary_key=True, autoincrement=True),
    Column("route_id", Integer, nullable=False),
    Column("month", String, nullable=False),
    Column("is_direct", Integer, nullable=True),  # 0/1/NULL, stessa semantica sopra
    Column("price_bucket_minor", Integer, nullable=False),
    Column("sent_at_ms", BigInteger, nullable=False),
)
Index(
    "ix_alerts_lookup",
    alerts_sent.c.route_id,
    alerts_sent.c.month,
    alerts_sent.c.is_direct,
    alerts_sent.c.price_bucket_minor,
    alerts_sent.c.sent_at_ms,
)


def now_ms() -> int:
    return int(time.time() * 1000)


def _run_schema_migrations(engine: Engine) -> None:
    """Migrazioni idempotenti additive (ALTER TABLE ... ADD COLUMN).

    IMPORTANTE (segnalato in review): metadata.create_all() crea SOLO le tabelle
    mancanti, non fa ALTER su tabelle gia' esistenti. Senza questa funzione,
    aggiungere una colonna alla definizione di una Table sopra e' un no-op su
    qualunque DB SQLite gia' popolato da run precedenti: il codice fallirebbe
    con "no such column" (o peggio, in modo silenzioso a seconda della query)
    alla prima esecuzione post-deploy. Le righe storiche prendono NULL, che e'
    semanticamente corretto (nessun hotel osservato per quelle righe).
    """
    with engine.begin() as conn:
        existing_cols = {
            row[1]  # PRAGMA table_info: (cid, name, type, notnull, dflt_value, pk)
            for row in conn.exec_driver_sql("PRAGMA table_info(price_observations)").fetchall()
        }
        if "hotel_price_minor" not in existing_cols:
            conn.exec_driver_sql(
                "ALTER TABLE price_observations ADD COLUMN hotel_price_minor INTEGER"
            )


def get_engine(db_path: str) -> Engine:
    engine = create_engine(f"sqlite:///{db_path}", future=True)

    # IMPORTANTE: PRAGMA impostati su una singola connessione non persistono
    # sulle altre connessioni del pool. Vanno riapplicati a ogni nuova
    # connessione fisica tramite l'evento "connect", altrimenti busy_timeout
    # torna silenziosamente al default del driver (5000ms) non appena il pool
    # ne apre una seconda.
    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA busy_timeout = 30000")
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.close()

    metadata.create_all(engine)
    _run_schema_migrations(engine)
    return engine


def _is_direct_filter(column, is_direct: bool | None):
    """Semantica esplicita per is_direct: None significa 'sconosciuto' (IS NULL),
    NON 'qualsiasi'. Filtrare per True/False/None sono tre bucket disgiunti,
    cosi' la baseline non mescola dati di natura diversa (bug segnalato in review).
    """
    if is_direct is None:
        return column.is_(None)
    return column == int(is_direct)


def start_scan(
    engine: Engine,
    origin_entity: str,
    month: str,
    scan_kind: str,
    market: str,
    locale: str,
    currency: str,
) -> int:
    with engine.begin() as conn:
        result = conn.execute(
            insert(scans).values(
                origin_entity=origin_entity,
                month=month,
                scan_kind=scan_kind,
                market=market,
                locale=locale,
                currency=currency,
                started_at_ms=now_ms(),
                status="running",
                http_status=None,
                num_results=None,
                error_message=None,
            )
        )
        return result.inserted_primary_key[0]


def finish_scan(
    engine: Engine,
    scan_id: int,
    status: str,
    num_results: int | None = None,
    http_status: int | None = None,
    error_message: str | None = None,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            update(scans)
            .where(scans.c.scan_id == scan_id)
            .values(
                status=status,
                num_results=num_results,
                http_status=http_status,
                error_message=error_message,
            )
        )


def get_or_create_route(
    engine: Engine,
    origin_entity: str,
    dest_entity: str,
    dest_name: str,
    dest_sky_code: str,
    dest_type: str,
) -> int:
    with engine.begin() as conn:
        row = conn.execute(
            select(routes.c.route_id).where(
                and_(routes.c.origin_entity == origin_entity, routes.c.dest_entity == dest_entity)
            )
        ).first()
        if row:
            return row[0]
        result = conn.execute(
            insert(routes).values(
                origin_entity=origin_entity,
                dest_entity=dest_entity,
                dest_name=dest_name,
                dest_sky_code=dest_sky_code,
                dest_type=dest_type,
            )
        )
        return result.inserted_primary_key[0]


def insert_observation(
    engine: Engine,
    scan_id: int,
    route_id: int,
    month: str,
    price_minor: int,
    currency: str,
    is_direct: bool | None,
    raw: dict,
    hotel_price_minor: int | None = None,
) -> int:
    with engine.begin() as conn:
        result = conn.execute(
            insert(price_observations).values(
                scan_id=scan_id,
                route_id=route_id,
                month=month,
                price_minor=price_minor,
                currency=currency,
                is_direct=(None if is_direct is None else int(is_direct)),
                observed_at_ms=now_ms(),
                raw_json=json.dumps(raw, ensure_ascii=False),
                hotel_price_minor=hotel_price_minor,
            )
        )
        return result.inserted_primary_key[0]


def upsert_discovered_countries(
    engine: Engine,
    discovered: list[tuple[str, str, str]],
) -> None:
    """Registra/aggiorna l'anagrafica paesi vista nell'ultima ricerca 'everywhere'.

    `discovered` e' una lista di (entity_id, name, sky_code). Un paese nuovo
    entra con last_scanned_ms=0 (in cima alla coda LRU). Un paese gia' noto
    NON viene toccato qui (last_scanned_ms si aggiorna solo quando lo si scansiona
    davvero via mark_country_scanned, non solo perche' e' ricomparso nell'everywhere).
    Nome/sky_code vengono comunque rinfrescati (possono cambiare/localizzarsi).
    """
    if not discovered:
        return
    with engine.begin() as conn:
        existing = {
            row[0]
            for row in conn.execute(select(countries.c.entity_id)).all()
        }
        for entity_id, name, sky_code in discovered:
            if entity_id in existing:
                conn.execute(
                    update(countries)
                    .where(countries.c.entity_id == entity_id)
                    .values(name=name, sky_code=sky_code)
                )
            else:
                conn.execute(
                    insert(countries).values(
                        entity_id=entity_id,
                        name=name,
                        sky_code=sky_code,
                        last_scanned_ms=0,
                        consecutive_empty_count=0,
                    )
                )


def get_countries_due_for_scan(engine: Engine, limit: int) -> list[tuple[str, str]]:
    """Coda LRU: i `limit` paesi non scansionati da piu' tempo (mai scansionati
    per primi, last_scanned_ms=0). Ritorna (entity_id, name)."""
    with engine.begin() as conn:
        # Tie-break esplicito su entity_id (segnalato in review): a parita' di
        # last_scanned_ms (es. tutti a 0 al primo giro) SQLite non garantisce
        # un ordine stabile/equo tra i pari; senza un secondo criterio la
        # rotazione seguirebbe di fatto l'ordine di scoperta nell'everywhere
        # (grosso modo prezzo crescente), sbilanciando la copertura.
        rows = conn.execute(
            select(countries.c.entity_id, countries.c.name)
            .order_by(countries.c.last_scanned_ms.asc(), countries.c.entity_id.asc())
            .limit(limit)
        ).all()
        return [(r[0], r[1]) for r in rows]


def mark_country_scanned(engine: Engine, entity_id: str, had_results: bool) -> None:
    """Aggiorna last_scanned_ms (sempre) e consecutive_empty_count (incrementa se
    la scansione non ha prodotto nessuna citta', azzera altrimenti). Va chiamato
    SOLO dopo che la richiesta HTTP e' andata a buon fine (anche se vuota):
    un errore/blocco non deve far avanzare la coda, altrimenti un paese
    "sfortunato" nell'ordine di scansione verrebbe silenziosamente saltato."""
    with engine.begin() as conn:
        if had_results:
            conn.execute(
                update(countries)
                .where(countries.c.entity_id == entity_id)
                .values(last_scanned_ms=now_ms(), consecutive_empty_count=0)
            )
        else:
            conn.execute(
                update(countries)
                .where(countries.c.entity_id == entity_id)
                .values(
                    last_scanned_ms=now_ms(),
                    consecutive_empty_count=countries.c.consecutive_empty_count + 1,
                )
            )


def get_recent_prices(
    engine: Engine,
    route_id: int,
    month: str,
    is_direct: bool | None,
    since_ms: int,
) -> list[int]:
    """Ritorna i price_minor osservati per route+month+is_direct dalla data indicata
    (finestra mobile). NOTA: il chiamante deve escludere l'osservazione corrente
    (valutare PRIMA di inserirla) per non contaminare la baseline con se stessa.
    """
    with engine.begin() as conn:
        conditions = [
            price_observations.c.route_id == route_id,
            price_observations.c.month == month,
            price_observations.c.observed_at_ms >= since_ms,
            _is_direct_filter(price_observations.c.is_direct, is_direct),
        ]
        rows = conn.execute(
            select(price_observations.c.price_minor).where(and_(*conditions))
        ).all()
        return [r[0] for r in rows]


def was_alert_sent_recently(
    engine: Engine,
    route_id: int,
    month: str,
    is_direct: bool | None,
    price_bucket_minor: int,
    since_ms: int,
) -> bool:
    with engine.begin() as conn:
        row = conn.execute(
            select(alerts_sent.c.alert_id).where(
                and_(
                    alerts_sent.c.route_id == route_id,
                    alerts_sent.c.month == month,
                    _is_direct_filter(alerts_sent.c.is_direct, is_direct),
                    alerts_sent.c.price_bucket_minor == price_bucket_minor,
                    alerts_sent.c.sent_at_ms >= since_ms,
                )
            )
        ).first()
        return row is not None


def record_alert_sent(
    engine: Engine,
    route_id: int,
    month: str,
    is_direct: bool | None,
    price_bucket_minor: int,
) -> None:
    with engine.begin() as conn:
        conn.execute(
            insert(alerts_sent).values(
                route_id=route_id,
                month=month,
                is_direct=(None if is_direct is None else int(is_direct)),
                price_bucket_minor=price_bucket_minor,
                sent_at_ms=now_ms(),
            )
        )
