"""Caricamento configurazione: parametri stabili da config.yaml, segreti da .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()


@dataclass
class DealDetectionConfig:
    min_samples: int
    rolling_window_days: int
    percentile_threshold: float
    absolute_max_price_eur: float
    alert_cooldown_hours: int


@dataclass
class NetworkConfig:
    request_timeout_seconds: int
    max_retries: int
    base_backoff_seconds: float
    jitter_seconds: float
    max_requests_per_run: int


@dataclass
class CountryWatch:
    entity_id: str
    name: str


@dataclass
class AppConfig:
    origin_entity_id: str
    origin_name: str
    market: str
    locale: str
    currency: str
    months_to_watch: list[str]
    country_watchlist: list[CountryWatch]
    # "manual": usa solo country_watchlist (comportamento storico).
    # "all": scansiona tutti i paesi del mondo scoperti via ricerca "everywhere",
    # a rotazione (coda LRU persistita in DB), country_scan_batch_size per run.
    country_watchlist_mode: str
    country_scan_batch_size: int
    deal_detection: DealDetectionConfig
    network: NetworkConfig
    db_path: str

    telegram_bot_token: str
    telegram_chat_id: str
    session_path: str


def load_config(config_path: str | None = None) -> AppConfig:
    path = Path(config_path or os.environ.get("CONFIG_PATH", "config.yaml"))
    if not path.exists():
        raise FileNotFoundError(
            f"Config file non trovato: {path}. Copia config.example.yaml in config.yaml e personalizzalo."
        )

    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID mancanti. Copia .env.example in .env e compilalo."
        )

    dd = raw["deal_detection"]
    net = raw["network"]

    return AppConfig(
        origin_entity_id=raw["origin"]["entity_id"],
        origin_name=raw["origin"].get("name", ""),
        market=raw["market"],
        locale=raw["locale"],
        currency=raw["currency"],
        months_to_watch=list(raw.get("months_to_watch", [])),
        country_watchlist=[
            CountryWatch(entity_id=c["entity_id"], name=c.get("name", ""))
            for c in raw.get("country_watchlist", [])
        ],
        country_watchlist_mode=raw.get("country_watchlist_mode", "manual"),
        country_scan_batch_size=int(raw.get("country_scan_batch_size", 30)),
        deal_detection=DealDetectionConfig(
            min_samples=dd["min_samples"],
            rolling_window_days=dd["rolling_window_days"],
            percentile_threshold=dd["percentile_threshold"],
            absolute_max_price_eur=dd["absolute_max_price_eur"],
            alert_cooldown_hours=dd["alert_cooldown_hours"],
        ),
        network=NetworkConfig(
            request_timeout_seconds=net["request_timeout_seconds"],
            max_retries=net["max_retries"],
            base_backoff_seconds=net["base_backoff_seconds"],
            jitter_seconds=net["jitter_seconds"],
            max_requests_per_run=net["max_requests_per_run"],
        ),
        db_path=raw["db"]["path"],
        telegram_bot_token=bot_token,
        telegram_chat_id=chat_id,
        session_path=os.environ.get("SESSION_PATH", "session.json"),
    )
