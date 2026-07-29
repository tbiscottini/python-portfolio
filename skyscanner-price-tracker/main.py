"""Entry point: orchestrazione di uno scan completo.

Pensato per essere lanciato periodicamente (cron / Task Scheduler). Con la
StaticSessionProvider attuale la sessione scade in ~30 minuti: se lo scan la
trova morta, invia un avviso Telegram e si ferma (niente retry ciechi contro
un blocco anti-bot).

IMPORTANTE: per ogni osservazione, evaluate_observation() va chiamata PRIMA di
insert_observation() per quella stessa osservazione: altrimenti la baseline si
contaminerebbe con se stessa (bug corretto in review, vedi deals.py).
"""
from __future__ import annotations

import atexit
import logging
import os
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import db
import deals
from config import CountryWatch, load_config
from notifier import TelegramNotifier
from parser import extract_location_observations, get_total_results
from session_provider import SessionExpiredError, StaticSessionProvider
from skyscanner_client import PxBlockedError, RequestBudgetExceeded, SkyscannerClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("main")

# Path assoluto e stabile: cron/Task Scheduler spesso girano con un CWD diverso
# dalle esecuzioni manuali, un path relativo farebbe finire il lock in posti
# diversi e due run smetterebbero di vedersi a vicenda.
LOCK_PATH = Path(__file__).resolve().parent / "skyscanner_scraper.lock"


class AlreadyRunningError(RuntimeError):
    pass


def _pid_is_alive(pid: int) -> bool:
    """Controllo di liveness del processo, senza dipendenze esterne (psutil).
    Su Windows os.kill(pid, 0) non esiste in senso Unix: usiamo tasklist.
    """
    if os.name == "nt":
        import subprocess

        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True, text=True, timeout=5,
            )
            return str(pid) in out.stdout
        except Exception:  # noqa: BLE001 - in dubbio, assumiamo vivo (fail-safe)
            return True
    else:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # esiste ma di un altro utente: consideralo vivo


def _acquire_lock() -> None:
    """Lockfile con recovery dello stale-lock: se il PID scritto nel file non
    corrisponde a un processo vivo (crash, SIGKILL, "Termina attivita'" del
    Task Scheduler - tutti casi in cui atexit NON scatta), il lock viene
    reclamato automaticamente invece di bloccare lo scraper per sempre.
    Creazione atomica via O_CREAT|O_EXCL per evitare la finestra TOCTOU tra
    "controllo esistenza" e "scrittura".
    Non e' un lock robusto multi-host, ma basta per un singolo cron locale.
    """
    if LOCK_PATH.exists():
        try:
            existing_pid = int(LOCK_PATH.read_text().strip())
        except (ValueError, OSError):
            existing_pid = None

        if existing_pid is not None and _pid_is_alive(existing_pid):
            raise AlreadyRunningError(
                f"Lockfile {LOCK_PATH} presente e PID {existing_pid} risulta ancora vivo: "
                "un'altra run e' probabilmente in corso."
            )

        logger.warning(
            "Lockfile %s presente ma il PID %s non e' vivo (run precedente terminata "
            "in modo anomalo, es. kill/crash): reclamo il lock.",
            LOCK_PATH, existing_pid,
        )
        try:
            LOCK_PATH.unlink()
        except OSError:
            pass

    try:
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise AlreadyRunningError(
            f"Lockfile {LOCK_PATH} creato da un'altra run concorrente nella stessa finestra "
            "di tempo (race persa)."
        )
    with os.fdopen(fd, "w") as f:
        f.write(str(os.getpid()))
    atexit.register(_release_lock)


def _release_lock() -> None:
    try:
        LOCK_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _pace_between_requests(cfg_network) -> None:
    """Pausa randomizzata tra richieste "country" andate a buon fine.

    IMPORTANTE (segnalato in review): SkyscannerClient._post ritorna subito su
    HTTP 200, senza alcun backoff: il jitter/backoff configurato scatta SOLO sui
    retry per errore. Scansionando molti paesi in sequenza (modalita' "all") le
    richieste andrebbero altrimenti a raffica back-to-back, un pattern
    facilmente distinguibile da PerimeterX. Riusiamo base_backoff_seconds/
    jitter_seconds della config come pacing "umano" di base, non solo come
    backoff d'errore.
    """
    delay = cfg_network.base_backoff_seconds + random.uniform(0, cfg_network.jitter_seconds)
    time.sleep(delay)


def _parse_month(month_str: str) -> tuple[int, int]:
    dt = datetime.strptime(month_str, "%Y-%m")
    return dt.year, dt.month


def _is_month_in_future_or_current(month_str: str) -> bool:
    year, month = _parse_month(month_str)
    now = datetime.now(timezone.utc)
    return (year, month) >= (now.year, now.month)


def _process_observations(
    engine, scan_id: int, month_str: str, origin_entity_id: str,
    observations, cfg_deal, pending_deals: list,
) -> tuple[int, int]:
    """Valuta+inserisce ogni osservazione nell'ordine corretto (evaluate PRIMA di
    insert). Ritorna (num_deals_candidati, num_osservazioni_salvate).

    IMPORTANTE: i deal candidati NON vengono notificati qui. Vengono solo
    accumulati in pending_deals (mutato in place) e inviati in UN digest unico
    a fine run da _flush_pending_deals() (vedi run()). Prima ogni deal generava
    un messaggio Telegram separato: con molte destinazioni in watchlist questo
    ha saturato il rate limit Telegram (20 msg/min sui gruppi), tenendo la run
    ferma in retry/backoff per minuti dentro la finestra di vita di ~25-30 min
    della sessione statica (segnalato in review).
    """
    num_deals = 0
    num_saved = 0
    now_ms = db.now_ms()

    for obs in observations:
        if obs.price_minor is None:
            continue

        route_id = db.get_or_create_route(
            engine, origin_entity_id, obs.dest_entity_id, obs.dest_name,
            obs.dest_sky_code, obs.dest_type,
        )

        # 1) VALUTA prima di scrivere: la baseline deve vedere solo storia pregressa.
        candidate = deals.evaluate_observation(
            engine, cfg_deal, route_id, obs.dest_name, obs.dest_sky_code,
            month_str, obs.price_minor, obs.currency, obs.is_direct, now_ms=now_ms,
            hotel_price_minor=obs.hotel_price_minor,
        )

        # 2) POI inserisci l'osservazione corrente nello storico.
        db.insert_observation(
            engine, scan_id, route_id, month_str, obs.price_minor, obs.currency,
            obs.is_direct, obs.raw, hotel_price_minor=obs.hotel_price_minor,
        )
        num_saved += 1

        # 3) Accumula per il digest finale se e' un deal e non e' soppresso dal
        # cooldown. mark_notified() viene chiamato SOLO dopo che il digest e'
        # stato consegnato davvero (vedi _flush_pending_deals): stesso principio
        # di prima, solo spostato a fine run invece che per singolo invio.
        if candidate and deals.should_notify(engine, cfg_deal, candidate, now_ms=now_ms):
            pending_deals.append(candidate)
            num_deals += 1

    return num_deals, num_saved


def _flush_pending_deals(engine, notifier, pending_deals: list, origin_name: str) -> int:
    """Invia in un digest unico tutti i deal candidati accumulati finora e marca
    come notificati solo quelli DAVVERO consegnati. Ritorna il numero di deal
    effettivamente notificati (da usare nel summary, non il numero di candidati
    trovati: un digest fallito non deve gonfiare il conteggio)."""
    delivered = notifier.send_deals_digest(pending_deals, origin_name)
    for candidate in delivered:
        deals.mark_notified(engine, candidate)
    return len(delivered)


def run() -> int:
    cfg = load_config()
    notifier = TelegramNotifier(cfg.telegram_bot_token, cfg.telegram_chat_id)

    try:
        _acquire_lock()
    except AlreadyRunningError as exc:
        logger.error(str(exc))
        # Notifica esplicita: senza, un lock rimasto appeso dopo un crash fa
        # smettere lo scraper di funzionare in silenzio per sempre.
        notifier.send_lock_warning(str(exc))
        return 1

    engine = db.get_engine(cfg.db_path)

    try:
        session_provider = StaticSessionProvider(cfg.session_path)
    except (FileNotFoundError, RuntimeError) as exc:
        logger.error("Impossibile inizializzare la sessione: %s", exc)
        notifier.send_session_expired_warning(detail=str(exc))
        return 1

    client = SkyscannerClient(
        session_provider=session_provider,
        network_config=cfg.network,
        market=cfg.market,
        locale=cfg.locale,
        currency=cfg.currency,
    )

    num_deals = 0
    num_errors = 0
    # Deal candidati (evaluate_observation + should_notify positivi) accumulati
    # durante la run, notificati in UN digest unico a fine run/exit path (vedi
    # _flush_pending_deals): mai inviarli uno per uno, vedi commento in
    # _process_observations.
    pending_deals: list[deals.DealCandidate] = []

    months = [m for m in cfg.months_to_watch if _is_month_in_future_or_current(m)]
    skipped = set(cfg.months_to_watch) - set(months)
    if skipped:
        logger.info("Mesi passati saltati (non piu' rilevanti): %s", sorted(skipped))

    if not months:
        # Guard (segnalato in review): senza questo, in mode "all" con un DB
        # gia' popolato la fase 3 girerebbe comunque sul batch letto dal DB
        # con un loop-mesi vuoto -> had_results_any_month resterebbe False
        # per costruzione (nessuna richiesta HTTP tentata) -> mark_country_scanned
        # avanzerebbe last_scanned_ms di TUTTI i paesi del batch e ne
        # incrementerebbe consecutive_empty_count SENZA aver mai interrogato
        # Skyscanner: corromperebbe silenziosamente l'ordine della coda LRU
        # (e i futuri "vicoli ciechi" del punto #4), con la run che termina
        # comunque con return 0 + summary come se fosse andata a buon fine.
        logger.error("Nessun mese futuro/corrente in months_to_watch: niente da scansionare.")
        return 1

    # --- Validazione pre-flight del budget (segnalato in review) ---
    # RequestBudget.consume() conta OGNI tentativo (retry inclusi) e la modalita'
    # "all" moltiplica le richieste "country" per il numero di paesi PER OGNI
    # MESE (stesso batch scansionato su tutti i mesi, non un batch diverso a
    # mese: vedi sotto). Senza questo controllo, un max_requests_per_run troppo
    # basso tronca la run a meta' in modo silenzioso (RequestBudgetExceeded
    # viene gestito come uscita "pulita" con status 0), dando l'illusione di
    # una copertura che non c'e' mai stata.
    # NOTA (segnalato in review): questo e' solo un floor SENZA retry. Con
    # max_retries>1, sotto 429/5xx reali il consumo effettivo puo' arrivare
    # fino a min_requests_needed * max_retries: il pre-flight NON garantisce
    # che la run non venga comunque troncata a meta' da RequestBudgetExceeded.
    # In quel caso la coda LRU si autoripara (i paesi non raggiunti restano in
    # testa al prossimo run), ma per rendere il taglio VISIBILE invece che
    # silenzioso, l'handler di RequestBudgetExceeded in fase 3 incrementa
    # num_errors e manda un warning dedicato prima di uscire.
    intended_country_count = (
        cfg.country_scan_batch_size if cfg.country_watchlist_mode == "all" else len(cfg.country_watchlist)
    )
    min_requests_needed = len(months) * (1 + intended_country_count)
    if min_requests_needed > cfg.network.max_requests_per_run:
        msg = (
            f"network.max_requests_per_run ({cfg.network.max_requests_per_run}) e' insufficiente "
            f"per {len(months)} mesi x (1 everywhere + {intended_country_count} country) = "
            f"{min_requests_needed} richieste minime (senza contare i retry). Alza il budget in "
            "config.yaml oppure riduci months_to_watch/country_scan_batch_size/country_watchlist."
        )
        logger.error(msg)
        notifier.send_session_expired_warning(detail=msg)
        return 1

    # Pacing "umano" applicato a OGNI richiesta della run tranne la primissima
    # (segnalato in review: limitarlo al solo loop country lasciava scoperte
    # proprio le transizioni everywhere->country e mese->mese, i punti piu'
    # sospetti per pattern-detection).
    any_request_issued = False

    def _pace_if_needed() -> None:
        nonlocal any_request_issued
        if any_request_issued:
            _pace_between_requests(cfg.network)
        any_request_issued = True

    # --- Fase 1: ricerca "everywhere" per ogni mese (dati + discovery paesi) ---
    for month_str in months:
        year, month = _parse_month(month_str)

        scan_id = db.start_scan(
            engine, cfg.origin_entity_id, month_str, "everywhere", cfg.market, cfg.locale, cfg.currency
        )
        _pace_if_needed()
        try:
            payload = client.search_everywhere(cfg.origin_entity_id, year, month)
        except (PxBlockedError, SessionExpiredError) as exc:
            logger.error("Blocco anti-bot / sessione morta durante 'everywhere' per %s: %s", month_str, exc)
            db.finish_scan(engine, scan_id, status="px_blocked", error_message=str(exc))
            # Non perdere i deal gia' trovati nei mesi precedenti di questa run:
            # digest di quanto accumulato finora, prima di mandare l'avviso e uscire.
            _flush_pending_deals(engine, notifier, pending_deals, cfg.origin_name)
            notifier.send_session_expired_warning(detail=str(exc))
            return 1  # sessione morta: fermarsi, non ha senso continuare gli altri mesi
        except RequestBudgetExceeded as exc:
            # Segnalato in review: il pre-flight su min_requests_needed protegge
            # solo il caso "0 retry". Sotto retry reali (429/5xx) il consumo
            # puo' comunque eccedere il budget a meta' run. La coda LRU si
            # autoripara (i paesi non raggiunti restano in testa al prossimo
            # run), ma qui rendiamo il taglio VISIBILE (num_errors + warning
            # dedicato) invece di lasciarlo indistinguibile da una run riuscita.
            logger.warning("Budget richieste esaurito, interrompo l'intera run: %s", exc)
            db.finish_scan(engine, scan_id, status="empty", error_message=str(exc))
            num_errors += 1
            num_deals = _flush_pending_deals(engine, notifier, pending_deals, cfg.origin_name)
            notifier.send_session_expired_warning(
                detail=f"Run troncata: budget richieste esaurito prima del completamento ({exc})"
            )
            notifier.send_run_summary(num_deals, num_errors)
            return 0
        except Exception as exc:  # noqa: BLE001 - vogliamo comunque loggare e proseguire
            logger.exception("Errore imprevisto durante 'everywhere' per %s", month_str)
            db.finish_scan(engine, scan_id, status="exception", error_message=str(exc))
            num_errors += 1
            continue

        observations = extract_location_observations(payload, cfg.currency)
        deals_found, num_saved = _process_observations(
            engine, scan_id, month_str, cfg.origin_entity_id,
            observations, cfg.deal_detection, pending_deals,
        )
        db.finish_scan(
            engine, scan_id, status=("ok" if observations else "empty"),
            num_results=get_total_results(payload),
        )
        logger.info(
            "Mese %s: %d osservazioni estratte, %d salvate, %d deal (everywhere).",
            month_str, len(observations), num_saved, deals_found,
        )

        # Discovery/refresh paesi (dest_type == "Nation"): idempotente, non
        # tocca last_scanned_ms dei paesi gia' noti. Nota (segnalato in
        # review): l'everywhere ha maxDestinations=200 condivisi tra Nation e
        # City e i paesi senza voli da questa origine quel mese non compaiono
        # affatto: la lista scoperta NON e' garantita completa al 100%, ma si
        # auto-arricchisce run dopo run.
        if cfg.country_watchlist_mode == "all":
            discovered_nations = [
                (obs.dest_entity_id, obs.dest_name, obs.dest_sky_code)
                for obs in observations
                if obs.dest_type == "Nation" and obs.dest_entity_id
            ]
            db.upsert_discovered_countries(engine, discovered_nations)

    # --- Fase 2: determina UNA VOLTA i paesi da scansionare per questo run ---
    # IMPORTANTE (bug corretto in review): calcolare il batch dentro il loop
    # mensile faceva avanzare la coda LRU ad ogni mese, cosi' agosto copriva i
    # paesi 1-30 e settembre i paesi 31-60 invece che GLI STESSI 30 paesi su
    # entrambi i mesi. Con min_samples=5 per (route, month) nella finestra
    # mobile, un paese toccato una volta ogni N run per un dato mese non
    # accumula mai abbastanza campioni: il rilevamento a percentile per le
    # citta' sarebbe di fatto morto. Il batch va fissato una volta e riusato
    # per tutti i mesi di QUESTO run.
    track_lru = cfg.country_watchlist_mode == "all"
    if track_lru:
        due = db.get_countries_due_for_scan(engine, cfg.country_scan_batch_size)
        countries_to_scan = [CountryWatch(entity_id=eid, name=name) for eid, name in due]
        logger.info("Modalita' 'all': %d paesi in coda per questo run.", len(countries_to_scan))
    else:
        countries_to_scan = cfg.country_watchlist

    # --- Fase 3: ricerca "country" (citta' piu' economiche) per ogni paese, su tutti i mesi ---
    for country in countries_to_scan:
        had_results_any_month = False

        for month_str in months:
            year, month = _parse_month(month_str)

            scan_id = db.start_scan(
                engine, cfg.origin_entity_id, month_str, "country", cfg.market, cfg.locale, cfg.currency
            )
            _pace_if_needed()
            try:
                payload = client.search_country(cfg.origin_entity_id, country.entity_id, year, month)
            except (PxBlockedError, SessionExpiredError) as exc:
                logger.error("Blocco anti-bot / sessione morta durante 'country' %s: %s", country.name, exc)
                db.finish_scan(engine, scan_id, status="px_blocked", error_message=str(exc))
                # Non perdere i deal gia' trovati (everywhere + paesi precedenti).
                _flush_pending_deals(engine, notifier, pending_deals, cfg.origin_name)
                notifier.send_session_expired_warning(detail=str(exc))
                return 1
            except RequestBudgetExceeded as exc:
                # Vedi commento gemello nella fase 1 "everywhere": senza questo
                # il taglio in fase 3 (il caso piu' frequente in mode "all",
                # essendo len(months) * intended_country_count richieste contro
                # le sole len(months) della fase 1) resterebbe indistinguibile
                # da una run riuscita.
                logger.warning("Budget richieste esaurito, interrompo l'intera run: %s", exc)
                db.finish_scan(engine, scan_id, status="empty", error_message=str(exc))
                num_errors += 1
                num_deals = _flush_pending_deals(engine, notifier, pending_deals, cfg.origin_name)
                notifier.send_session_expired_warning(
                    detail=f"Run troncata: budget richieste esaurito prima del completamento ({exc})"
                )
                notifier.send_run_summary(num_deals, num_errors)
                return 0
            except Exception as exc:  # noqa: BLE001
                logger.exception("Errore imprevisto durante 'country' %s", country.name)
                db.finish_scan(engine, scan_id, status="exception", error_message=str(exc))
                num_errors += 1
                continue

            city_observations = extract_location_observations(payload, cfg.currency)
            deals_found, num_saved = _process_observations(
                engine, scan_id, month_str, cfg.origin_entity_id,
                city_observations, cfg.deal_detection, pending_deals,
            )
            db.finish_scan(
                engine, scan_id, status=("ok" if city_observations else "empty"),
                num_results=get_total_results(payload),
            )
            logger.info(
                "Mese %s, paese %s: %d osservazioni estratte, %d salvate, %d deal (country).",
                month_str, country.name, len(city_observations), num_saved, deals_found,
            )
            if city_observations:
                had_results_any_month = True

        # Avanza la coda LRU UNA VOLTA per paese, dopo aver tentato tutti i mesi
        # di questo run (non ad ogni mese: vedi nota sopra). had_results e'
        # l'OR sui mesi, cosi' un mese senza citta' non azzera il segnale
        # positivo di un altro mese dello stesso paese nello stesso run.
        if track_lru:
            db.mark_country_scanned(engine, country.entity_id, had_results=had_results_any_month)

    num_deals = _flush_pending_deals(engine, notifier, pending_deals, cfg.origin_name)
    notifier.send_run_summary(num_deals, num_errors)
    logger.info("Scan completato: %d offerte notificate, %d errori.", num_deals, num_errors)
    return 0


if __name__ == "__main__":
    sys.exit(run())
