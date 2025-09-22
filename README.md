# AI-Enhanced Running Shoe ETL (RunRepeat + UPCitemdb + DeepSeek)

This project builds an **ETL pipeline** that:

1. **Scrapes** brand-specific running shoe pages from **RunRepeat**
2. **Enriches** each row with a **GTIN** (EAN) via **UPCitemdb** (trial API)
3. **Enhances** the dataset with an AI-generated **“use case”** label via **DeepSeek**
4. **Cleans & exports** everything to a tidy **CSV**

The result is a structured dataset of shoes (brand, model, price, weight, drop, plate, GTIN, AI “use case”, url) that you can feed into downstream analytics or apps.

---

## Why this is useful

* **Single source of truth:** Aggregates specs scattered across product pages into a clean CSV.
* **Product identity:** Adds **GTIN** where available (useful for joining with retail/catalog data).
* **AI insight:** DeepSeek classifies each shoe’s **optimal use case** as exactly one of:

  * `recovery run`
  * `long run`
  * `tempo run`
  * `track workout`
  * `race day`
    This turns raw specs (e.g., weight, drop, plate) into a practical recommendation you can sort/filter on.

---

## Project layout

```
.
├─ main.py                     # Scraper, GTIN enrichment, CSV writer
├─ deepseek_enrichment.py      # All DeepSeek AI logic (prompts, calls, validation)
├─ requirements.txt            # (optional) dependencies pinning
└─ README.md
```

**Separation of concerns:**
All AI logic (prompts, API calls, retries, normalization) lives in `deepseek_enrichment.py`.
`main.py` only imports and calls `enrich_use_case_on_df(...)`.

---

## How it works (overview)

1. **Scrape RunRepeat (brand pages only):**

   * Finds the brand’s listing page and paginates it.
   * Collects product URLs that match the brand slug (e.g., `/hoka-…`).
   * Parses each product page for: `brand`, `model` (cleans out “review”), `price`, `weight`, `drop`, **`plate`** (first sentence from structured specs only), and `url`.

2. **Data quality:**

   * Validates formats (price pattern, `oz` for weight, `mm` for drop).
   * Only accepts `plate` from structured specs; **returns `"none"`** if missing to avoid random prose.
   * Deduplicates by `(brand, model)`.

3. **UPCitemdb (GTIN):**

   * Queries the trial search endpoint for likely matches.
   * Requires brand alignment + model token overlap.
   * **Fail-fast**: If the API returns 403/429 (quota/rate limit), the program stops further UPC calls and fills the rest with `"n/a"` so your run finishes quickly.

4. **DeepSeek AI “use case”:**

   * Reads `DEEPSEEK_API_KEY` from your environment.
   * Sends a compact prompt with the shoe’s specs.
   * Normalizes the model’s answer to one of the **five allowed labels**; otherwise `"n/a"`.
   * Caches by `(brand, model)` to avoid duplicate calls.
   * Gentle retries + backoff for robustness.

5. **Export:**

   * Writes `runrepeat_<brand-slug>.csv`.

---

## Setup

### 1) Python & virtual environment

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
```

### 2) Install dependencies

```bash
pip install requests beautifulsoup4 pandas
# optional if you want .env auto-loaded:
pip install python-dotenv
```

*(If you prefer a file, create a `requirements.txt` with those packages and run `pip install -r requirements.txt`.)*

### 3) Environment variables

Set your DeepSeek API key:

**Option A: export in your terminal**

```bash
# macOS/Linux
export DEEPSEEK_API_KEY="sk-...yourkey..."

# Windows PowerShell
$env:DEEPSEEK_API_KEY="sk-...yourkey..."
```

**Option B: use a `.env` file** (in the same folder as `main.py`)

```
DEEPSEEK_API_KEY=sk-...yourkey...
```

Install `python-dotenv` so it auto-loads.

---

## Usage

### Basic run (full pipeline)

```bash
python main.py --brand "ASICS" --max 20 --pages 6 --debug
```

### Useful flags

* `--brand "HOKA"`: Brand to scrape (e.g., ASICS, HOKA, Nike, etc.)
* `--max 20`: Maximum shoes to output (default 20)
* `--pages 6`: Max listing pages to scan (default 6)
* `--debug`: Verbose logging
* `--no-upc`: Skip GTIN enrichment (faster while debugging)
* `--no-ai`: Skip DeepSeek enrichment
* `--ai-workers 4`: Concurrency for DeepSeek calls (default 4)

### Examples

```bash
# Scrape + AI, but skip GTIN to go faster
python main.py --brand "HOKA" --no-upc --debug

# Scrape only (no APIs) to test selectors
python main.py --brand "Nike" --no-upc --no-ai --debug

# Tame concurrency if your network is flaky
python main.py --brand "Saucony" --ai-workers 2 --debug
```

### Output

CSV is created in the current folder:

```
runrepeat_<brand-slug>.csv
```

**Columns:**

```
brand, model, price, weight, drop, plate, gtin, use case, url
```

---

## AI enhancements (DeepSeek): what & why

* **What:** Adds a single categorical field `use case` selected from
  `recovery run | long run | tempo run | track workout | race day`.
* **Why it matters:** Specs alone (weight/drop/plate) can be hard to compare. The AI step converts those specs into a practical **intent** you can act on:

  * Filter “race day” shoes for your next 5K/10K.
  * Group “long run” or “recovery run” shoes for easy mileage.
  * Identify “tempo run” or “track workout” models for faster sessions.

The module validates outputs, applies strict label mapping, and falls back to `"n/a"` if anything looks off—so your dataset stays clean.

---

## Respectful scraping & reliability

* **Exponential backoff & retry limit** for both scraping and API calls.
* Short **timeouts** to avoid “frozen” terminals.
* **Fail-fast** on UPC trial quota (403/429) to prevent noisy logs and long waits.
* `plate` comes from structured specs only; if absent, you get `"none"` instead of random text.

---

## Troubleshooting

* **`[ai] DEEPSEEK_API_KEY is missing`**
  Your process can’t see the env var. Export it in the same terminal you run the script, or create a `.env` file and install `python-dotenv`. Quick test:

  ```bash
  python -c "import os; print(os.getenv('DEEPSEEK_API_KEY'))"
  ```

* **UPC lookups repeat or slow down**
  That’s usually the trial quota. Use `--no-upc` or keep default behavior (the script auto-disables UPC calls after 403/429 and fills `"n/a"`).

* **Too few results**
  Increase `--pages` or `--max`. Some brands list more models than others.

* **Terminal “hangs”**
  Use `--debug` to see progress. Press `Ctrl+C` to interrupt, or use `gtimeout 90s python main.py ...` (macOS: `brew install coreutils`).

---

## Notes & limitations

* The **UPCitemdb trial** is rate-limited and may not return GTINs for every model—expect some `"n/a"`.
* Scraping depends on page structure; minor site changes may require selector tweaks.
* AI labels are **heuristics** based on specs; when specs are incomplete, the model returns its best guess or `"n/a"`.

---

## License & attribution

* Scraped data belongs to their respective owners; follow each site’s terms of use.
* This repo is for educational/demo ETL purposes.
* DeepSeek is used via an OpenAI-compatible API; you supply your own key via `DEEPSEEK_API_KEY`.

---

## Next steps (ideas)

* Add **pros/cons** parsing and sentiment scoring.
* Use **brand-specific rules** to further improve AI classification.
* Cache HTTP & API results locally to speed up reruns.
* Add CI checks for data quality (regex validation, missing rates, etc.).

Happy running 🏃‍♀️🏃!
