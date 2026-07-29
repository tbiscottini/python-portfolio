"""Client HTTP per l'endpoint web-unified-search di Skyscanner (non ufficiale).

ATTENZIONE: endpoint non documentato, protetto da PerimeterX. Fragile per design.
Ogni richiesta passa attraverso un SessionProvider (vedi session_provider.py):
non chiamare requests direttamente altrove nel progetto.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass

import requests

from config import NetworkConfig
from session_provider import SessionExpiredError, SessionProvider

logger = logging.getLogger(__name__)

BASE_URL = "https://www.skyscanner.it/g/radar/api/v2/web-unified-search/"


class PxBlockedError(RuntimeError):
    """La risposta indica un blocco/challenge di PerimeterX. NON ritentare alla cieca."""


class RequestBudgetExceeded(RuntimeError):
    """Superato il numero massimo di richieste consentite per questa run."""


@dataclass
class RequestBudget:
    max_requests: int
    used: int = 0

    def consume(self) -> None:
        if self.used >= self.max_requests:
            raise RequestBudgetExceeded(
                f"Raggiunto il limite di {self.max_requests} richieste per questa run."
            )
        self.used += 1


class SkyscannerClient:
    def __init__(
        self,
        session_provider: SessionProvider,
        network_config: NetworkConfig,
        market: str,
        locale: str,
        currency: str,
        budget: RequestBudget | None = None,
    ):
        self._session_provider = session_provider
        self._net = network_config
        self.market = market
        self.locale = locale
        self.currency = currency
        self._budget = budget or RequestBudget(max_requests=network_config.max_requests_per_run)

    def _headers(self, referer: str | None = None) -> dict:
        headers = self._session_provider.get_headers(extra_referer=referer)
        # Pin espliciti indipendentemente da cosa contiene il cookie: evita di
        # mischiare valute/locale diversi nello storico prezzi.
        headers.update(
            {
                "x-skyscanner-currency": self.currency,
                "x-skyscanner-locale": self.locale,
                "x-skyscanner-market": self.market,
            }
        )
        return headers

    def _post(self, payload: dict, referer: str | None = None) -> dict:
        last_exc: Exception | None = None
        for attempt in range(1, self._net.max_retries + 1):
            self._budget.consume()
            headers = self._headers(referer=referer)
            try:
                resp = requests.post(
                    BASE_URL,
                    headers=headers,
                    json=payload,
                    timeout=self._net.request_timeout_seconds,
                )
            except requests.RequestException as exc:
                last_exc = exc
                logger.warning("Errore di rete (tentativo %d): %s", attempt, exc)
                self._sleep_backoff(attempt)
                continue

            if resp.status_code == 200:
                return resp.json()

            if resp.status_code == 403 or self._looks_like_px_challenge(resp):
                self._session_provider.mark_dead()
                raise PxBlockedError(
                    f"Blocco anti-bot (status={resp.status_code}). Sessione marcata morta, "
                    "NON ritentare automaticamente: rigenera session.json."
                )

            if resp.status_code == 429:
                logger.warning("Rate limited (429), backoff lungo.")
                self._sleep_backoff(attempt, extra_multiplier=3)
                continue

            if 500 <= resp.status_code < 600:
                logger.warning("Errore server %d (tentativo %d).", resp.status_code, attempt)
                self._sleep_backoff(attempt)
                continue

            # Altri status inattesi: non ritentare, fallisci esplicitamente.
            resp.raise_for_status()

        raise RuntimeError(
            f"Richiesta fallita dopo {self._net.max_retries} tentativi: {last_exc}"
        )

    @staticmethod
    def _looks_like_px_challenge(resp: requests.Response) -> bool:
        ctype = resp.headers.get("content-type", "")
        if "text/html" in ctype and resp.status_code != 200:
            return True
        if "perimeterx" in resp.text[:2000].lower():
            return True
        return False

    def _sleep_backoff(self, attempt: int, extra_multiplier: float = 1.0) -> None:
        base = self._net.base_backoff_seconds * (2 ** (attempt - 1)) * extra_multiplier
        jitter = random.uniform(0, self._net.jitter_seconds)
        time.sleep(base + jitter)

    def search_everywhere(self, origin_entity_id: str, year: int, month: int, referer: str | None = None) -> dict:
        """Ricerca 'everywhere' dall'origine per il mese dato: prezzo piu' economico per paese."""
        payload = {
            "cabinClass": "ECONOMY",
            "childAges": [],
            "adults": 1,
            "legs": [
                {
                    "legOrigin": {"@type": "entity", "entityId": origin_entity_id},
                    "legDestination": {"@type": "everywhere"},
                    "dates": {"@type": "month", "year": year, "month": month},
                },
                {
                    "legOrigin": {"@type": "everywhere"},
                    "legDestination": {"@type": "entity", "entityId": origin_entity_id},
                    "dates": {"@type": "month", "year": year, "month": month},
                },
            ],
            "options": {"fareAttributes": {"selectedFareAttributes": []}, "maxDestinations": 200},
        }
        return self._post(payload, referer=referer)

    def search_country(
        self,
        origin_entity_id: str,
        destination_entity_id: str,
        year: int,
        month: int,
        referer: str | None = None,
    ) -> dict:
        """Ricerca all'interno di un paese/destinazione: citta' piu' economiche."""
        payload = {
            "cabinClass": "ECONOMY",
            "childAges": [],
            "adults": 1,
            "legs": [
                {
                    "legOrigin": {"@type": "entity", "entityId": origin_entity_id},
                    "legDestination": {"@type": "entity", "entityId": destination_entity_id},
                    "dates": {"@type": "month", "year": year, "month": month},
                    "placeOfStay": destination_entity_id,
                },
                {
                    "legOrigin": {"@type": "entity", "entityId": destination_entity_id},
                    "legDestination": {"@type": "entity", "entityId": origin_entity_id},
                    "dates": {"@type": "month", "year": year, "month": month},
                },
            ],
            "options": {"fareAttributes": {"selectedFareAttributes": []}, "maxDestinations": 200},
        }
        return self._post(payload, referer=referer)
