"""Invio notifiche Telegram: sia offerte trovate, sia avvisi operativi
(es. sessione scaduta) - questi ultimi sono must-have con un SessionProvider
statico e fragile: senza, lo script smette silenziosamente di funzionare e
sembra solo che "non ci siano offerte".
"""
from __future__ import annotations

import logging
import time

import requests

from deals import DealCandidate

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"

# Numero massimo di tentativi su 429 (rate limit Telegram). Non infinito: un batch
# con molti deal non deve bloccarsi a oltranza su una chat che continua a rispondere
# 429 (es. gruppo con limite particolarmente basso).
MAX_RATE_LIMIT_RETRIES = 3
# Cap sul retry_after suggerito da Telegram: un valore patologicamente alto non deve
# far restare ferma l'intera run (segnalato in review).
MAX_RETRY_AFTER_SECONDS = 60

# Margine di sicurezza sotto il limite reale di Telegram (4096 caratteri) per
# i messaggi di digest: usato per decidere quando spezzare in piu' messaggi.
MAX_DIGEST_CHARS = 3500


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str):
        self._bot_token = bot_token
        self._chat_id = chat_id

    def _send(self, text: str) -> bool:
        """Ritorna True se il messaggio e' stato consegnato, False altrimenti.

        IMPORTANTE (bug segnalato in review): il valore di ritorno esiste apposta
        perche' i chiamanti (vedi main.py) devono sapere se la notifica e' DAVVERO
        arrivata prima di marcarla come "notificata" nel dedup/cooldown (altrimenti
        un 429 la sopprimerebbe per alert_cooldown_hours pur non essendo mai stata
        recapitata - perdita silenziosa e permanente, non solo temporanea).

        Su 429 (rate limit, comune sui gruppi/supergruppi: chat_id negativo, limite
        Telegram piu' basso che sulle chat private) rispetta il `retry_after`
        restituito dall'API invece di un delay fisso indovinato, con un numero
        limitato di tentativi e un cap di sicurezza sull'attesa.
        """
        url = f"{TELEGRAM_API_BASE}/bot{self._bot_token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }

        for attempt in range(1, MAX_RATE_LIMIT_RETRIES + 1):
            try:
                resp = requests.post(url, json=payload, timeout=15)
            except requests.RequestException as exc:
                logger.error("Errore di rete inviando notifica Telegram: %s", exc)
                return False

            if resp.status_code == 200:
                return True

            if resp.status_code == 429:
                retry_after = MAX_RETRY_AFTER_SECONDS
                try:
                    retry_after = int((resp.json().get("parameters") or {}).get("retry_after", retry_after))
                except (ValueError, TypeError, AttributeError):
                    # AttributeError: "parameters" presente ma null, o resp.json()
                    # non e' un dict (es. lista) - input di rete non fidato su un
                    # path di errore, non ci si puo' affidare al solo ValueError/
                    # TypeError (segnalato in review).
                    pass
                # Clamp anche verso il basso: un retry_after negativo (mai visto da
                # Telegram in pratica, ma e' input di rete) farebbe sollevare
                # ValueError da time.sleep() se non normalizzato qui.
                retry_after = max(0, min(retry_after, MAX_RETRY_AFTER_SECONDS))
                logger.warning(
                    "Telegram 429 (rate limit), tentativo %d/%d, attendo %ds: %s",
                    attempt, MAX_RATE_LIMIT_RETRIES, retry_after, resp.text,
                )
                if attempt < MAX_RATE_LIMIT_RETRIES:
                    time.sleep(retry_after + 0.5)
                    continue
                logger.error("Rate limit Telegram persistente, messaggio scartato dopo %d tentativi.", attempt)
                return False

            logger.error("Invio Telegram fallito: %s %s", resp.status_code, resp.text)
            return False

        return False

    def send_deal(self, candidate: DealCandidate, origin_name: str) -> bool:
        """Ritorna True solo se il messaggio e' stato davvero consegnato: il
        chiamante (main.py) deve usarlo per decidere se marcare il deal come
        notificato nel dedup/cooldown (bug corretto in review: prima si marcava
        a prescindere dall'esito, sopprimendo per 24h notifiche mai arrivate)."""
        price = candidate.price_minor / 100
        direct_label = {True: "diretto", False: "con scalo", None: "?"}[candidate.is_direct]
        text = (
            f"✈️ <b>Offerta trovata!</b>\n"
            f"{origin_name} → {candidate.dest_name} ({candidate.dest_sky_code})\n"
            f"Mese: {candidate.month}\n"
            f"Prezzo: <b>{price:.2f} {candidate.currency}</b> ({direct_label})\n"
            f"Motivo: {candidate.reason}"
        )
        # Hotel e totale sono SOLO informativi (display), mai usati per rilevare
        # il deal: Skyscanner non fornisce notti/occupazione per l'hotel "da",
        # quindi il totale non e' una grandezza comparabile su cui basare alert
        # o baseline percentile (segnalato in review).
        if candidate.hotel_price_minor is not None:
            hotel_price = candidate.hotel_price_minor / 100
            total = (candidate.price_minor + candidate.hotel_price_minor) / 100
            text += (
                f"\nHotel: ~{hotel_price:.2f} {candidate.currency} (a persona, da, notti non specificate)"
                f"\nTotale indicativo: ~{total:.2f} {candidate.currency} (volo + hotel, base non confrontabile tra destinazioni)"
            )
        return self._send(text)

    @staticmethod
    def _format_deal_line(candidate: DealCandidate) -> str:
        price = candidate.price_minor / 100
        direct_label = {True: "diretto", False: "con scalo", None: "?"}[candidate.is_direct]
        line = (
            f"• {candidate.dest_name} ({candidate.dest_sky_code}) {candidate.month}: "
            f"<b>{price:.2f} {candidate.currency}</b> ({direct_label}, {candidate.reason})"
        )
        if candidate.hotel_price_minor is not None:
            hotel_price = candidate.hotel_price_minor / 100
            line += f" — hotel ~{hotel_price:.2f} {candidate.currency}/notte (da, notti non specificate)"
        return line

    def send_deals_digest(self, candidates: list[DealCandidate], origin_name: str) -> list[DealCandidate]:
        """Invia le offerte trovate in UN SOLO messaggio (o pochi, se troppe per
        il limite di Telegram), invece di un messaggio Telegram per offerta.

        IMPORTANTE (segnalato in review): con molte destinazioni in watchlist,
        un messaggio per offerta ha saturato il rate limit Telegram (20 msg/min
        sui gruppi), facendo restare la run ferma in retry/backoff per minuti
        dentro la finestra di vita di ~25-30 min della sessione statica.

        Ritorna la sottolista dei candidate DAVVERO consegnati (quelli nei chunk
        per cui _send ha avuto successo): stesso principio di send_deal, il
        chiamante deve marcare come notificato solo cio' che e' arrivato per
        davvero, altrimenti un chunk fallito sopprimerebbe quelle offerte dal
        dedup/cooldown per alert_cooldown_hours pur non essendo mai state
        recapitate.
        """
        if not candidates:
            return []

        delivered: list[DealCandidate] = []
        header = f"✈️ <b>{len(candidates)} offerte da {origin_name}</b>\n\n"

        chunk_lines: list[str] = []
        chunk_candidates: list[DealCandidate] = []
        chunk_len = len(header)

        def _flush() -> None:
            nonlocal chunk_lines, chunk_candidates, chunk_len
            if not chunk_lines:
                return
            text = header + "\n".join(chunk_lines)
            if self._send(text):
                delivered.extend(chunk_candidates)
            else:
                logger.warning(
                    "Digest non consegnato per %d offerte, NON marcate come notificate: "
                    "ritentabili al prossimo run.", len(chunk_candidates),
                )
            chunk_lines = []
            chunk_candidates = []
            chunk_len = len(header)

        for candidate in candidates:
            line = self._format_deal_line(candidate)
            # +1 per il newline che unira' questa riga alle precedenti nel chunk.
            if chunk_lines and chunk_len + len(line) + 1 > MAX_DIGEST_CHARS:
                _flush()
            chunk_lines.append(line)
            chunk_candidates.append(candidate)
            chunk_len += len(line) + 1

        _flush()
        return delivered

    def send_session_expired_warning(self, detail: str = "") -> None:
        text = (
            "⚠️ <b>Sessione Skyscanner scaduta o bloccata.</b>\n"
            "Lo scraper non puo' piu' fare richieste. Rigenera session.json dal browser.\n"
            f"{detail}"
        ).strip()
        self._send(text)

    def send_lock_warning(self, detail: str) -> None:
        text = (
            "⚠️ <b>Scraper non partito: lock gia' presente.</b>\n"
            "Un'altra run sembra ancora attiva (o il lock e' rimasto appeso in modo anomalo).\n"
            f"{detail}"
        ).strip()
        self._send(text)

    def send_run_summary(self, num_deals: int, num_errors: int) -> None:
        if num_deals == 0 and num_errors == 0:
            return  # niente da dire, evita spam su run "silenziosamente ok"
        text = f"Scan completato: {num_deals} offerte, {num_errors} errori."
        self._send(text)
