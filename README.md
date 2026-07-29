# Portfolio di Progetti Python di Tommaso Biscottini

Questa è una collezione curata dei miei migliori progetti personali, realizzati per dimostrare le mie competenze in Data Engineering, automazione di processi e integrazione di API.

---

### 1. End-to-End Data Pipeline & Grocery Optimizer
*Progetto completo all'interno della cartella: [`esselunga-grocery-optimizer`](./esselunga-grocery-optimizer)*

Una pipeline di dati completa che estrae, pulisce e analizza oltre 17.000 prodotti dal sito di Esselunga. Il progetto culmina con l'implementazione di un modello di **Programmazione Lineare (PuLP)** per trovare il paniere alimentare a costo minimo che rispetta complessi vincoli nutrizionali.

**Tecnologie:** Python, Pandas, Selenium, PuLP, concurrent.futures.

---

### 2. Tuscany Real Estate Intelligence
*Progetto completo all'interno della cartella: [`tuscany-realestate-intelligence`](./tuscany-realestate-intelligence)*

Un sistema di analisi del mercato immobiliare toscano che raccoglie dati giornalieri, li aggrega in un dataset storico e genera una heatmap dei margini di profitto potenziali per zona.

**Tecnologie:** Python, Pandas, Matplotlib.

---

### 3. AI-Powered PDF-to-Anki Card Generator
*Progetto completo all'interno della cartella: [`pdf-to-anki-gemini`](./pdf-to-anki-gemini)*

Uno strumento di automazione che legge un file PDF, invia il testo all'**API di Google Gemini** per una sintesi intelligente e la creazione di domande, e infine aggiunge le flashcard generate automaticamente all'applicazione Anki tramite **AnkiConnect**.

**Tecnologie:** Python, Google Gemini API, PyMuPDF, AnkiConnect.

---

### 4. Advanced Web Scraper for Dynamic Websites
*Progetto completo all'interno della cartella: [`justwatch-infinite-scroll-scraper`](./justwatch-infinite-scroll-scraper)*

Uno scraper avanzato che utilizza **Playwright** per estrarre dati da siti web dinamici che caricano contenuti tramite scroll infinito, ottimizzato per la velocità bloccando il caricamento di risorse non necessarie.

**Tecnologie:** Python, Playwright, asyncio.

---

### 5. Skyscanner Flight Deal Tracker
*Progetto completo all'interno della cartella: [`skyscanner-price-tracker`](./skyscanner-price-tracker)*

Uno scraper che monitora periodicamente i prezzi dei voli su Skyscanner, storicizza le osservazioni in SQLite e invia alert Telegram quando un prezzo scende sotto una soglia statistica calcolata su una finestra mobile.

**Tecnologie:** Python, SQLAlchemy/SQLite, requests, Telegram Bot API.
