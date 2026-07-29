"""Astrazione per la sessione anti-bot verso Skyscanner (PerimeterX/Akamai-protected).

Non chiamare mai skyscanner_client direttamente con cookie hardcoded: passa sempre
attraverso un SessionProvider, cosi' il meccanismo di refresh e' sostituibile senza
toccare il client HTTP.

Implementazioni:
- StaticSessionProvider: legge session.json capturato a mano dal browser. Adatto SOLO
  a run manuali/di test: i cookie scadono in ~30-60 minuti (vedi __Secure-session_id JWT).
- BrowserRefreshSessionProvider (TODO, milestone 2): usa Playwright per navigare la home
  Skyscanner, lasciare eseguire il sensor JS di PerimeterX, ed estrarre cookie freschi.
  Necessario per il cron non presidiato.
"""
from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


class SessionExpiredError(RuntimeError):
    """Sollevata quando la sessione e' scaduta o bloccata (403/challenge PX) e va rinnovata."""


@dataclass
class SessionData:
    cookie: str
    user_agent: str
    x_skyscanner_traveller_context: str
    x_skyscanner_trustedfunnelid: str
    x_skyscanner_utid: str
    x_skyscanner_viewid: str
    referer: str


class SessionProvider(ABC):
    @abstractmethod
    def get_headers(self, extra_referer: str | None = None) -> dict:
        """Ritorna gli header HTTP completi (incluso Cookie) da usare nella richiesta."""

    @abstractmethod
    def is_alive(self) -> bool:
        """Controllo euristico rapido (es. presenza file, timestamp non troppo vecchio)."""

    @abstractmethod
    def mark_dead(self) -> None:
        """Da chiamare quando una risposta indica sessione morta (403 / challenge PX)."""

    @abstractmethod
    def refresh(self) -> None:
        """Rinnova la sessione. Puo' essere no-op / sollevare NotImplementedError per Static."""


class StaticSessionProvider(SessionProvider):
    """Sessione statica letta da un file JSON catturato manualmente dal browser.

    Uso previsto: esecuzione manuale / validazione end-to-end iniziale. NON adatta
    a cron non presidiato: quando i cookie scadono, is_alive() torna False e le
    chiamate sollevano SessionExpiredError finche' non si rigenera session.json a mano.
    """

    # Consideriamo la sessione "probabilmente morta" oltre questa eta', anche se
    # non abbiamo ancora ricevuto un 403: i cookie di sessione Skyscanner osservati
    # scadono in circa 30 minuti.
    MAX_AGE_SECONDS = 25 * 60

    def __init__(self, session_path: str):
        self._path = Path(session_path)
        self._dead = False
        self._data: SessionData | None = None
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            raise FileNotFoundError(
                f"Session file non trovato: {self._path}. "
                "Copia session.example.json in session.json e incolla i cookie catturati dal browser."
            )
        with open(self._path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self._data = SessionData(
            cookie=raw["cookie"],
            user_agent=raw["user_agent"],
            x_skyscanner_traveller_context=raw["x_skyscanner_traveller_context"],
            x_skyscanner_trustedfunnelid=raw["x_skyscanner_trustedfunnelid"],
            x_skyscanner_utid=raw["x_skyscanner_utid"],
            x_skyscanner_viewid=raw["x_skyscanner_viewid"],
            referer=raw["referer"],
        )
        self._dead = False
        if "INCOLLA_QUI" in self._data.cookie:
            raise RuntimeError(
                "session.json contiene ancora il placeholder di esempio: incolla i cookie reali."
            )

    def get_headers(self, extra_referer: str | None = None) -> dict:
        if not self.is_alive():
            raise SessionExpiredError(
                "Sessione statica scaduta o marcata morta: rigenera session.json dal browser."
            )
        d = self._data
        assert d is not None
        return {
            "accept": "application/json",
            "accept-language": "en-US,en;q=0.9,it-IT;q=0.8,it;q=0.7",
            "content-type": "application/json",
            "cookie": d.cookie,
            "dnt": "1",
            "origin": "https://www.skyscanner.it",
            "referer": extra_referer or d.referer,
            "user-agent": d.user_agent,
            "sec-fetch-dest": "empty",
            "sec-fetch-mode": "cors",
            "sec-fetch-site": "same-origin",
            "x-skyscanner-channelid": "banana",
            "x-skyscanner-combined-results-hotel-polling": "true",
            "x-skyscanner-combined-results-rail": "true",
            "x-skyscanner-consent-adverts": "true",
            "x-skyscanner-devicedetection-ismobile": "false",
            "x-skyscanner-devicedetection-istablet": "false",
            "x-skyscanner-skip-accommodation-carhire": "true",
            "x-skyscanner-traveller-context": d.x_skyscanner_traveller_context,
            "x-skyscanner-trustedfunnelid": d.x_skyscanner_trustedfunnelid,
            "x-skyscanner-utid": d.x_skyscanner_utid,
            "x-skyscanner-viewid": d.x_skyscanner_viewid,
            "x-radar-combined-explore-generic-results": "1",
            "x-radar-combined-explore-unfocused-locations-use-real-data": "1",
        }

    def is_alive(self) -> bool:
        if self._dead:
            return False
        age = self._path.stat().st_mtime
        import time

        return (time.time() - age) < self.MAX_AGE_SECONDS

    def mark_dead(self) -> None:
        logger.warning("Sessione marcata come morta (403/challenge o scadenza).")
        self._dead = True

    def refresh(self) -> None:
        # Nessun refresh automatico possibile: e' statica. Ricarica da disco nel caso
        # l'utente abbia appena aggiornato session.json manualmente.
        try:
            self._load()
        except FileNotFoundError:
            raise SessionExpiredError(
                "Sessione morta e nessun session.json aggiornato disponibile: "
                "rigenera il file dal browser."
            )
