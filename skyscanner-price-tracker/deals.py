"""Logica di detection delle offerte: baseline a finestra mobile + percentile,
guard cold-start, separazione per route E per is_direct, dedup/cooldown alert.

IMPORTANTE (bug corretto in review): evaluate_observation va chiamata PRIMA di
inserire l'osservazione corrente nel DB, altrimenti get_recent_prices la
rileggerebbe e la baseline si confronterebbe contro se stessa (ogni prima
osservazione di una rotta diventerebbe automaticamente un "deal percentile",
e il cold-start guard sarebbe off-by-one). L'ordine corretto e' imposto da
main.py: evaluate -> insert -> (se serve) notify.

Modulo separato da main.py apposta: testabile a parte rielaborando raw_json
storico senza fare nuove richieste di rete.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.engine import Engine

import db
from config import DealDetectionConfig

# Ampiezza del bucket di prezzo (in centesimi) usato per il dedup degli alert:
# due prezzi che cadono nello stesso bucket entro il cooldown non generano due notifiche.
ALERT_BUCKET_MINOR = 500  # 5 EUR

MS_PER_DAY = 24 * 60 * 60 * 1000
MS_PER_HOUR = 60 * 60 * 1000


@dataclass
class DealCandidate:
    route_id: int
    dest_name: str
    dest_sky_code: str
    month: str
    price_minor: int
    currency: str
    is_direct: bool | None
    reason: str  # "percentile" | "absolute" | "percentile+absolute"
    # Solo display: MAI usato nella detection (rawPrice hotel non ha basi di
    # confronto note - notti/occupazione non presenti nel payload Skyscanner,
    # segnalato in review). None se hotelQuotes assente/non parsabile.
    hotel_price_minor: int | None = None


def _percentile(values: list[int], pct: float) -> float:
    """Percentile semplice (nearest-rank interpolato) su lista di interi."""
    if not values:
        raise ValueError("Lista vuota")
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    k = (len(ordered) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return float(ordered[f])
    d0 = ordered[f] * (c - k)
    d1 = ordered[c] * (k - f)
    return d0 + d1


def evaluate_observation(
    engine: Engine,
    cfg: DealDetectionConfig,
    route_id: int,
    dest_name: str,
    dest_sky_code: str,
    month: str,
    price_minor: int,
    currency: str,
    is_direct: bool | None,
    now_ms: int | None = None,
    hotel_price_minor: int | None = None,
) -> DealCandidate | None:
    """Ritorna un DealCandidate se il prezzo osservato e' un'offerta, altrimenti None.

    ATTENZIONE: chiamare PRIMA di db.insert_observation() per questa stessa
    osservazione, altrimenti la baseline include se stessa (bug gia' corretto
    una volta, non reintrodurlo).

    Regole:
    - Guard cold-start: serve almeno `min_samples` osservazioni storiche PREGRESSE
      per route+is_direct (is_direct=None e' un bucket "sconosciuto" a se', non
      "qualsiasi": non frammenta ma nemmeno mescola nature diverse).
    - Baseline su finestra mobile (rolling_window_days), non all-time min: niente
      ratchet irreversibile verso il basso, niente avvelenamento da outlier one-shot.
    - Percentile (nearest-rank), non media: robusto agli outlier.
    - Anche soglia assoluta indipendente, utile soprattutto in cold-start.
    """
    now_ms = now_ms if now_ms is not None else db.now_ms()
    since_ms = now_ms - cfg.rolling_window_days * MS_PER_DAY
    history = db.get_recent_prices(engine, route_id, month, is_direct, since_ms)

    absolute_threshold_minor = round(cfg.absolute_max_price_eur * 100)
    is_absolute_deal = price_minor <= absolute_threshold_minor

    is_percentile_deal = False
    if len(history) >= cfg.min_samples:
        baseline = _percentile(history, cfg.percentile_threshold)
        is_percentile_deal = price_minor <= baseline

    if not (is_absolute_deal or is_percentile_deal):
        return None

    if is_absolute_deal and is_percentile_deal:
        reason = "percentile+absolute"
    elif is_percentile_deal:
        reason = "percentile"
    else:
        reason = "absolute"

    return DealCandidate(
        route_id=route_id,
        dest_name=dest_name,
        dest_sky_code=dest_sky_code,
        month=month,
        price_minor=price_minor,
        currency=currency,
        is_direct=is_direct,
        reason=reason,
        hotel_price_minor=hotel_price_minor,
    )


def should_notify(
    engine: Engine, cfg: DealDetectionConfig, candidate: DealCandidate, now_ms: int | None = None
) -> bool:
    """Applica il cooldown/dedup: non ri-notificare lo stesso route/month/is_direct/
    price-bucket entro la finestra di cooldown configurata.
    """
    now_ms = now_ms if now_ms is not None else db.now_ms()
    bucket = round(candidate.price_minor / ALERT_BUCKET_MINOR) * ALERT_BUCKET_MINOR
    since_ms = now_ms - cfg.alert_cooldown_hours * MS_PER_HOUR
    already_sent = db.was_alert_sent_recently(
        engine, candidate.route_id, candidate.month, candidate.is_direct, bucket, since_ms
    )
    return not already_sent


def mark_notified(engine: Engine, candidate: DealCandidate) -> None:
    bucket = round(candidate.price_minor / ALERT_BUCKET_MINOR) * ALERT_BUCKET_MINOR
    db.record_alert_sent(engine, candidate.route_id, candidate.month, candidate.is_direct, bucket)
