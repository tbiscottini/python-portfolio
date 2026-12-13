# Ticket Triage Prototype — decision-model style

Prototipo locale di **triage automatico di ticket IT service desk**, ispirato ai
*decision model* di GitHub Copilot (`decisions.ask`, public preview dal
12 dicembre 2026): invece di chiedere a un modello chat una risposta in testo
libero da interpretare, dichiari in anticipo **domande strutturate** (sì/no,
scelta multipla, punteggio) e ricevi una **probabilità per ogni risposta**, in
una sola chiamata con contesto condiviso (fino a 32 domande).

> ⚠️ **Privacy**: questo prototipo usa solo ticket **sintetici inventati**.
> Mai dati reali di clienti, utenti o dell'azienda — né nel dataset, né verso
> un account AI personale. In un contesto aziendale servirebbero approvazione
> IT/security e configurazione enterprise.

## Il problema

Al service desk L1/L1.5 ogni ticket va letto, classificato, prioritizzato e
deciso se escalarlo a L2, spesso in due lingue (IT/EN). È lavoro ripetitivo e
strutturato: perfetto per un decision model, che restituisce probabilità
utilizzabili da regole e dashboard, non prosa da parsare.

## Architettura

```
data/tickets.json          24 ticket sintetici IT/EN
        │
ticket_triage/questions.py le 4 domande strutturate (categoria, escalation,
        │                  urgenza, lingua) — qui ne useresti fino a 32
ticket_triage/engine.py    interfaccia DecisionEngine + mock locale
        │                  deterministico (keyword → softmax, offline)
ticket_triage/copilot_adapter.py  adapter per il vero Copilot SDK (disabilitato)
        │
ticket_triage/triage.py    risposte → categoria, priorità P1–P4, L2 sì/no,
        │                  prossima azione suggerita
ticket_triage/cli.py       tabella a video + results.csv per Power BI
tests/test_triage.py       unittest (probabilità, determinismo, categorie…)
```

Il punto chiave: mock e vero decision model implementano la **stessa
interfaccia** `ask(ticket, questions) -> list[DecisionAnswer]`. Cambiare
motore è una riga in `cli.py`.

## Come eseguire

Nessuna dipendenza esterna, solo Python 3.10+.

```bash
cd ticket-triage-prototype
python -m ticket_triage.cli          # demo: tabella + results.csv
python -m unittest discover -s tests -v
```

Opzioni: `--input data/tickets.json --output results.csv`.

## Esempio di output

```
Triaged 24 synthetic tickets (local mock decision engine)

ID        Lang  Category            Conf Pri  L2?   P(L2)   Urg  Next action
----------------------------------------------------------------------------
INC0001   it    account_password    0.97 P3   no     0.17  0.43  Verify identity, reset password...
INC0017   it    network_vpn         0.67 P2   YES    0.93  0.43  Check VPN client version and gateway...
INC0024   en    business_app        0.67 P1   YES    0.77  0.99  Collect error code and transaction...
```

`results.csv` contiene una riga per ticket: categoria, confidenza, priorità,
escalation e sua probabilità, urgenza, prossima azione.

## Collegare il vero decision model

In `ticket_triage/copilot_adapter.py` trovi lo scheletro documentato. In sintesi:

- **Copilot SDK**: RPC `decisions.ask` (fino a 32 domande, contesto condiviso),
  `models.list` per scoprire i modelli (es. `gpt-6-luna-decisions`,
  `microsoft-decision-1-1`).
- **CLI headless**: `copilot -p --decision` con il contesto su stdin.
- È una **public preview**: sintassi e prezzi possono cambiare, i modelli non
  compaiono nel selettore interattivo. Serve un piano Copilot e, per dati di
  lavoro, l'approvazione dell'azienda.

## Limiti (onesti)

- Il motore locale è un **mock a parole chiave**: deterministico e testabile,
  ma non capisce il linguaggio. Le probabilità sono indicative, non calibrate.
- La rilevazione lingua è euristica; la priorità è una formula semplice.
- Nessuna integrazione ITSM (BMC Helix ecc.): input/output sono file.

## Idee di estensione

- **Power BI**: importa `results.csv` (Get Data → Text/CSV) e costruisci una
  dashboard: ticket per categoria/priorità, tasso di escalation, confidenza
  media, split IT/EN. Ottimo esercizio in ottica PL-300.
- Aggiungi domande: duplicato probabile? impatto su più utenti? sentiment?
  (fino a 32 in una chiamata).
- Confronta mock vs decision model vero sugli stessi ticket sintetici e misura
  accuratezza/calibratura in un notebook.
- Genera 500 ticket sintetici e allena un classificatore classico
  (scikit-learn) come baseline da confrontare.

## English summary

Local, offline prototype of IT service-desk ticket triage in the style of
GitHub Copilot decision models (`decisions.ask`): structured questions in,
probabilities out. Ships with 24 synthetic IT/EN tickets, a deterministic
keyword-based mock engine, a disabled/documented adapter for the real SDK, a
CLI that prints a table and writes `results.csv` (Power BI-ready), and unit
tests. No real customer data, ever.
