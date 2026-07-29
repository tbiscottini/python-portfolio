"""Test manuale end-to-end (no rete): parser -> db -> deals, usando un payload
di esempio salvato su disco. Da lanciare con: python tests_manual/run_pipeline_test.py

Verifica esplicitamente il bug di autocontaminazione corretto in review: la
prima osservazione di una rotta NON deve risultare "deal percentile" contro
se stessa (deve valere solo la soglia assoluta, se applicabile).
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import db
import deals
from config import DealDetectionConfig
from parser import _parse_hotel_price_string, extract_location_observations, get_total_results

# --- Test mirati su _parse_hotel_price_string (edge case fail-closed, review) ---
assert _parse_hotel_price_string("€ 0", "EUR") is None, "Zero deve essere scartato (dato sporco)"
assert _parse_hotel_price_string("€ -50", "EUR") is None, "Negativo deve essere scartato"
assert _parse_hotel_price_string("CHF 120", "CHF") is None, (
    "Valuta fuori dalla mappa nota deve fallire chiuso, non bypassare la validazione"
)
assert _parse_hotel_price_string("AU$ 50", "USD") is None, (
    "Simbolo $ con prefisso paese ambiguo (AU$/CA$) deve essere scartato per USD"
)
assert _parse_hotel_price_string("€ 90,50", "EUR") == 9050
assert _parse_hotel_price_string("€ 1.234", "EUR") == 123400
print("Test edge-case _parse_hotel_price_string (0/negativo/valuta ignota/simbolo ambiguo) OK.")

# Null-safety: hotelQuotes/standard presenti ma con valore JSON null (non solo
# chiave assente) NON deve far esplodere il parser (bug critico segnalato in review).
_null_hotel_payload = {
    "everywhereDestination": {
        "context": {"totalResults": 1},
        "results": [{
            "id": "location-1", "type": "LOCATION",
            "content": {
                "location": {"id": "1", "skyCode": "XX", "name": "Test", "type": "Nation"},
                "flightQuotes": {"cheapest": {"price": "€ 30", "rawPrice": 30.0, "direct": True}},
                "hotelQuotes": None,
            },
        }],
    }
}
_null_obs = extract_location_observations(_null_hotel_payload, "EUR")
assert len(_null_obs) == 1 and _null_obs[0].hotel_price_minor is None
print("Test null-safety hotelQuotes=null OK (nessun crash).")

DB_PATH = "test_pipeline.db"
if os.path.exists(DB_PATH):
    os.remove(DB_PATH)

engine = db.get_engine(DB_PATH)

with open(Path(__file__).parent / "sample_everywhere.json", encoding="utf-8") as f:
    payload = json.load(f)

observations = extract_location_observations(payload, "EUR")
print(f"Osservazioni estratte: {len(observations)}")
for o in observations:
    print(" -", o.dest_name, o.dest_sky_code, o.price_minor, o.is_direct, "hotel:", o.hotel_price_minor)

assert len(observations) == 3, "Deve scartare l'ADVERT e la destinazione senza prezzo (Bhutan)"
assert observations[0].dest_name == "Italia"
assert observations[0].price_minor == 3500
assert get_total_results(payload) == 168

obs_by_name = {o.dest_name: o for o in observations}
# Caso 1: hotelQuotes presente e parsabile ("€ 90" -> 9000 centesimi).
assert obs_by_name["Italia"].hotel_price_minor == 9000, (
    f"Parsing hotelQuotes fallito, atteso 9000, ottenuto {obs_by_name['Italia'].hotel_price_minor!r}"
)
# Caso 2: hotelQuotes completamente assente -> None, ma il volo resta valido.
assert obs_by_name["Belgio"].hotel_price_minor is None
assert obs_by_name["Belgio"].price_minor == 5000
# Caso 3: hotelQuotes presente ma stringa non parsabile (nessun numero) -> None
# (fail-closed), il volo resta comunque valido.
assert obs_by_name["Olanda"].hotel_price_minor is None
assert obs_by_name["Olanda"].price_minor == 4500

print("Test hotelQuotes (presente/assente/non-parsabile) OK.")

cfg = DealDetectionConfig(
    min_samples=1,
    rolling_window_days=30,
    percentile_threshold=50,
    absolute_max_price_eur=40,
    alert_cooldown_hours=24,
)

now_ms = db.now_ms()
scan_id = db.start_scan(engine, "95673831", "2026-08", "everywhere", "IT", "it-IT", "EUR")

results = {}
for obs in observations:
    route_id = db.get_or_create_route(
        engine, "95673831", obs.dest_entity_id, obs.dest_name, obs.dest_sky_code, obs.dest_type
    )

    # Ordine corretto: valuta PRIMA di inserire (niente autocontaminazione).
    candidate = deals.evaluate_observation(
        engine, cfg, route_id, obs.dest_name, obs.dest_sky_code, "2026-08",
        obs.price_minor, obs.currency, obs.is_direct, now_ms=now_ms,
        hotel_price_minor=obs.hotel_price_minor,
    )
    db.insert_observation(
        engine, scan_id, route_id, "2026-08", obs.price_minor, obs.currency, obs.is_direct, obs.raw,
        hotel_price_minor=obs.hotel_price_minor,
    )

    print(f"   candidate per {obs.dest_name}: {candidate}")
    results[obs.dest_name] = candidate

    if candidate:
        should = deals.should_notify(engine, cfg, candidate, now_ms=now_ms)
        print(f"   should_notify: {should}")
        assert should is True
        deals.mark_notified(engine, candidate)
        # Seconda valutazione identica: deve essere soppressa dal cooldown
        should_again = deals.should_notify(engine, cfg, candidate, now_ms=now_ms)
        assert should_again is False, "Il dedup/cooldown alert non funziona"

db.finish_scan(engine, scan_id, status="ok", num_results=get_total_results(payload))

# Italia a 35 EUR e' sotto la soglia assoluta di 40 -> deve generare un deal (assoluto,
# non percentile: e' la prima osservazione, non c'e' storia pregressa).
assert results["Italia"] is not None
assert results["Italia"].reason == "absolute", (
    f"Atteso 'absolute' (no storia pregressa), ottenuto {results['Italia'].reason!r}. "
    "Se e' 'percentile' o 'percentile+absolute', il bug di autocontaminazione e' tornato."
)

# Belgio a 50 EUR NON e' sotto la soglia assoluta (40) e non ha storia pregressa
# (min_samples=1 richiede >=1 campione PREGRESSO, che non c'e') -> nessun deal.
assert results["Belgio"] is None, (
    f"Atteso nessun deal per Belgio (prima osservazione, sopra soglia assoluta), "
    f"ottenuto {results['Belgio']!r}. Bug di autocontaminazione/off-by-one sul cold-start."
)

# hotel_price_minor deve arrivare fino al DealCandidate (solo display) e mai
# influenzare reason/detection: Italia ha hotel parsabile, quindi deve comparire.
assert results["Italia"].hotel_price_minor == 9000
assert results["Italia"].reason == "absolute"  # invariato: hotel non entra nella detection

# Verifica persistenza: hotel_price_minor salvato correttamente in DB (incluso
# il caso Belgio/Olanda -> NULL, non un valore fasullo).
with engine.begin() as conn:
    from sqlalchemy import select
    rows = conn.execute(
        select(db.price_observations.c.month, db.price_observations.c.hotel_price_minor)
    ).all()
    hotel_values = {r[1] for r in rows}
    assert 9000 in hotel_values, "hotel_price_minor di Italia non persistito correttamente"
    assert None in hotel_values, "hotel_price_minor NULL (Belgio/Olanda) non persistito correttamente"

print("\nTUTTI I TEST PASSATI (incluso il fix anti-autocontaminazione e hotelQuotes).")
engine.dispose()
try:
    os.remove(DB_PATH)
except PermissionError:
    pass  # su Windows il file puo' restare bloccato un istante: non critico per il test
