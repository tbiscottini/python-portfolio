"""Estrae le osservazioni di prezzo (LOCATION entries) dal payload grezzo Skyscanner."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Simbolo/codice valuta atteso nella stringa "price" di hotelQuotes, per validare
# che non stiamo interpretando un numero in una valuta diversa da quella richiesta.
# hotelQuotes NON ha un rawPrice numerico come flightQuotes: solo una stringa
# localizzata (es. "€ 131"), quindi il parsing e' intrinsecamente piu' fragile.
_CURRENCY_SYMBOLS = {
    "EUR": "€",
    "USD": "$",
    "GBP": "£",
}

# Match un numero con eventuali separatori di migliaia (. o ,) e un separatore
# decimale opzionale. Non tentiamo di disambiguare 1.234 vs 1,234 in modo
# "intelligente": se il formato e' ambiguo, _parse_hotel_price_string rifiuta
# (fail-closed) piuttosto che indovinare un numero sbagliato che finirebbe
# silenziosamente nello storico.
_NUMBER_RE = re.compile(r"[\d.,]+")


@dataclass
class LocationPriceObservation:
    dest_entity_id: str
    dest_name: str
    dest_sky_code: str
    dest_type: str  # Nation | City | ...
    price_minor: int | None  # centesimi; None se assente (nessun prezzo disponibile)
    currency: str
    is_direct: bool | None
    hotel_price_minor: int | None  # centesimi; None se hotelQuotes assente o non parsabile
    raw: dict


def _to_minor_units(raw_price: float | None) -> int | None:
    if raw_price is None:
        return None
    return round(raw_price * 100)


def _parse_hotel_price_string(raw: str | None, expected_currency: str) -> int | None:
    """Estrae il prezzo hotel (centesimi) da una stringa localizzata tipo "€ 131".

    Fail-closed per progettazione: hotelQuotes non ha un rawPrice numerico come
    flightQuotes (segnalato in review), quindi ogni ambiguita' sul formato o
    sulla valuta deve risultare in None + log WARNING, MAI in un numero
    "indovinato" che finirebbe silenziosamente nello storico dei prezzi.
    """
    if not raw:
        return None

    # Fail-closed anche su valuta sconosciuta: se non abbiamo un simbolo di
    # riferimento non possiamo validare nulla, quindi NON parsiamo alla cieca
    # (bug segnalato in review: valuta fuori dal dict bypassava ogni controllo).
    expected_symbol = _CURRENCY_SYMBOLS.get(expected_currency)
    if expected_symbol is None:
        logger.warning(
            "Valuta %r non nella mappa dei simboli noti: impossibile validare "
            "hotelQuotes.standard.price %r in modo sicuro, scarto.",
            expected_currency, raw,
        )
        return None
    if expected_symbol not in raw:
        logger.warning(
            "hotelQuotes.standard.price %r non contiene il simbolo atteso per %s "
            "(%s): scarto per evitare di registrare un prezzo nella valuta sbagliata.",
            raw, expected_currency, expected_symbol,
        )
        return None
    # Simboli '$'/'£' condivisi da piu' valute (AU$, CA$, HK$, ...): il solo
    # simbolo non basta a garantire la valuta giusta. Per ora accettiamo il
    # rischio residuo per USD/GBP (nessuna prefissatura da scartare in modo
    # affidabile senza un parser di valute dedicato), ma lo segnaliamo.
    if expected_currency in ("USD", "GBP") and re.search(r"[A-Za-z]{2}\s*" + re.escape(expected_symbol), raw):
        logger.warning(
            "hotelQuotes.standard.price %r sembra avere un prefisso di paese prima del "
            "simbolo (es. AU$/CA$): valuta ambigua, scarto per sicurezza.",
            raw,
        )
        return None

    match = _NUMBER_RE.search(raw)
    if match is None:
        logger.warning("hotelQuotes.standard.price %r non contiene un numero riconoscibile.", raw)
        return None

    # Il segno '-' non fa parte di _NUMBER_RE (solo cifre e separatori): se
    # precede immediatamente il match, verrebbe silenziosamente perso e un
    # negativo diventerebbe positivo (bug segnalato in review). Controllo
    # esplicito PRIMA di normalizzare, non ci si puo' affidare a value<=0 dopo.
    prefix = raw[:match.start()].rstrip()
    if prefix.endswith("-"):
        logger.warning("hotelQuotes.standard.price %r sembra un valore negativo, scarto.", raw)
        return None

    number_str = match.group(0)
    # Se compaiono sia '.' che ',' assumiamo che l'ultimo dei due sia il separatore
    # decimale (convenzione comune sia it che en); se compare solo uno dei due
    # separatori con >=3 cifre dopo, e' quasi certamente un separatore di migliaia,
    # non decimale (es. "1.234" = 1234, non 1.234). Qualsiasi altro caso ambiguo -> None.
    if "." in number_str and "," in number_str:
        last_sep_pos = max(number_str.rfind("."), number_str.rfind(","))
        integer_part = re.sub(r"[.,]", "", number_str[:last_sep_pos])
        decimal_part = number_str[last_sep_pos + 1:]
        normalized = f"{integer_part}.{decimal_part}"
    elif "." in number_str:
        parts = number_str.split(".")
        if len(parts) == 2 and len(parts[1]) == 3:
            normalized = number_str.replace(".", "")  # separatore di migliaia
        elif len(parts) == 2 and len(parts[1]) in (1, 2):
            normalized = number_str  # separatore decimale
        else:
            logger.warning("hotelQuotes.standard.price %r ha un formato numerico ambiguo.", raw)
            return None
    elif "," in number_str:
        parts = number_str.split(",")
        if len(parts) == 2 and len(parts[1]) == 3:
            normalized = number_str.replace(",", "")  # separatore di migliaia
        elif len(parts) == 2 and len(parts[1]) in (1, 2):
            normalized = number_str.replace(",", ".")  # separatore decimale
        else:
            logger.warning("hotelQuotes.standard.price %r ha un formato numerico ambiguo.", raw)
            return None
    else:
        normalized = number_str

    try:
        value = float(normalized)
    except ValueError:
        logger.warning("hotelQuotes.standard.price %r non convertibile in numero.", raw)
        return None

    # Fail-closed su zero/negativo (segnalato in review): "0" e' quasi certamente
    # un dato sporco/sentinella, non un hotel gratis; e la regex numerica non
    # cattura il segno '-', quindi un eventuale negativo diventerebbe positivo
    # silenziosamente se non lo scartiamo qui a valle.
    if value <= 0:
        logger.warning("hotelQuotes.standard.price %r ha valore non positivo (%s), scarto.", raw, value)
        return None

    return round(value * 100)


def extract_location_observations(payload: dict, currency: str) -> list[LocationPriceObservation]:
    """Naviga la struttura {everywhereDestination|countryDestination}.results[] e
    ritorna una osservazione per ogni risultato di tipo LOCATION con un flightQuotes.cheapest.
    Ignora gli ADVERT.
    """
    root_key = None
    for candidate in ("everywhereDestination", "countryDestination"):
        if candidate in payload:
            root_key = candidate
            break
    if root_key is None:
        return []

    results = payload[root_key].get("results", [])
    observations: list[LocationPriceObservation] = []

    for item in results:
        if item.get("type") != "LOCATION":
            continue
        # ".get(k, {})" non protegge dal caso "chiave presente con valore null"
        # (stessa classe di crash gia' corretta per hotelQuotes/standard sotto,
        # segnalata in review su queste righe sorelle): "or {}" copre entrambi
        # i casi, chiave assente e chiave presente ma None.
        content = item.get("content") or {}
        location = content.get("location") or {}
        flight_quotes = content.get("flightQuotes") or {}
        cheapest = flight_quotes.get("cheapest")
        if cheapest is None:
            continue  # nessun volo disponibile per questa destinazione

        # hotelQuotes puo' essere completamente assente (es. destinazioni senza
        # hotel indicizzati): l'osservazione del volo resta comunque valida.
        # IMPORTANTE (crash segnalato in review): ".get(k, {})" ritorna il default
        # SOLO se la chiave manca, non se e' presente con valore null/None. Un
        # payload reale con "hotelQuotes": null o "standard": null altrimenti fa
        # esplodere .get() su NoneType e killa l'intera run (extract_location_
        # observations e' fuori dal try/except di rete in main.py). "or {}" copre
        # entrambi i casi (chiave assente E chiave presente ma null).
        hotel_quotes = content.get("hotelQuotes") or {}
        hotel_standard = hotel_quotes.get("standard") or {}
        hotel_price_str = hotel_standard.get("price")
        hotel_price_minor = _parse_hotel_price_string(hotel_price_str, currency)

        observations.append(
            LocationPriceObservation(
                dest_entity_id=location.get("id", ""),
                dest_name=location.get("name", ""),
                dest_sky_code=location.get("skyCode", ""),
                dest_type=location.get("type", ""),
                price_minor=_to_minor_units(cheapest.get("rawPrice")),
                currency=currency,
                is_direct=cheapest.get("direct"),
                hotel_price_minor=hotel_price_minor,
                raw=item,
            )
        )

    return observations


def get_total_results(payload: dict) -> int:
    for candidate in ("everywhereDestination", "countryDestination"):
        if candidate in payload:
            return payload[candidate].get("context", {}).get("totalResults", 0)
    return 0
