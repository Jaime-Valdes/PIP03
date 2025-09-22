#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
main.py
RunRepeat brand scraper -> CSVs

Writes TWO files:
  1) runrepeat_<brand-slug>_raw.csv     # scraped & cleaned only (no APIs)
  2) runrepeat_<brand-slug>.csv         # enriched with GTIN (UPCitemdb) + AI "use case" (DeepSeek)

Flags:
  --no-upc      Skip UPCitemdb GTIN enrichment
  --no-ai       Skip DeepSeek enrichment
  --ai-workers  Concurrency for DeepSeek calls (default 4)
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List, Optional
from urllib.parse import quote_plus, urlparse

import pandas as pd
import requests
from bs4 import BeautifulSoup

# -------- AI enrichment comes ONLY from this module --------
# Ensure deepseek_enrichment.py is in the same folder.
import deepseek_enrichment as dse

# ------------------------ Config ------------------------

BASE = "https://runrepeat.com"
CATALOG = f"{BASE}/catalog/running-shoes"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}
CONNECT_TIMEOUT, READ_TIMEOUT = 6, 10
RETRY_LIMIT = 4
BACKOFF_BASE = 0.6
JITTER = (0.0, 0.35)

# UPCitemdb trial API (no key needed)
UPC_SEARCH = "https://api.upcitemdb.com/prod/trial/search"
MAX_UPC_CALLS = 40  # soft cap per run
_UPC_AVAILABLE = True
_UPC_CALLS = 0

# Brand normalization map
BRAND_MAP: Dict[str, str] = {
    "hoka one one": "HOKA", "hoka": "HOKA",
    "asics": "ASICS", "nike": "Nike", "brooks": "Brooks",
    "saucony": "Saucony", "adidas": "Adidas", "new balance": "New Balance",
    "altra": "Altra", "mizuno": "Mizuno", "on": "On", "puma": "Puma",
    "reebok": "Reebok", "topo": "Topo Athletic", "topo athletic": "Topo Athletic",
}

session = requests.Session()
session.headers.update(HEADERS)

# ------------------------ HTTP (with polite backoff) ------------------------

def http_get(url: str, params: Optional[dict] = None, label: str = "") -> Optional[requests.Response]:
    """Return 200 Response or None; retries transient issues with backoff."""
    for attempt in range(RETRY_LIMIT):
        try:
            if label:
                print(f"[http] {label} {attempt+1}/{RETRY_LIMIT}: {url}")
            r = session.get(url, params=params, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*JITTER))
                continue
            return r if r.status_code == 200 else None
        except requests.RequestException:
            time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*JITTER))
    if label:
        print(f"[http] giving up: {url}")
    return None

def http_get_with_status(url: str, params: Optional[dict] = None, label: str = "") -> Optional[requests.Response]:
    """Return Response even on non-200 so callers (UPC) can react to 403/429."""
    for attempt in range(RETRY_LIMIT):
        try:
            if label:
                print(f"[http] {label} {attempt+1}/{RETRY_LIMIT}: {url}")
            r = session.get(url, params=params, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
            if r.status_code in (403, 429):
                return r  # fail-fast for UPC trial errors
            if r.status_code in (500, 502, 503, 504):
                time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*JITTER))
                continue
            return r
        except requests.RequestException:
            time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*JITTER))
    if label:
        print(f"[http] giving up: {url}")
    return None

# ------------------------ Helpers ------------------------

def norm_brand(name: str) -> str:
    return BRAND_MAP.get(name.strip().lower(), name.strip())

def slug_brand(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")

def squash(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = re.sub(r"\s+", " ", s).strip()
    return s or None

def first_sentence(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\s*(learn more.*)$", "", s, flags=re.I)
    sent = re.split(r"(?<=[.!?])\s+", s)[0]
    sent = re.split(r"\s*[;–-]\s*", sent)[0].strip()
    return sent or None

def fetch_html(url: str, debug: bool = False) -> Optional[str]:
    resp = http_get(url, label="page" if debug else "")
    return resp.text if resp else None

def is_product_url_for_brand(url: str, brand: str) -> bool:
    path = urlparse(url).path
    return bool(re.fullmatch(r"/[a-z0-9-]+", path)) and path.startswith("/" + slug_brand(brand) + "-")

def parse_listing_urls(html: str, brand: str) -> List[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls: List[str] = []
    for a in soup.select("a[href^='/']"):
        href = a.get("href") or ""
        if not re.fullmatch(r"/[a-z0-9-]+", href):
            continue
        if href.startswith(("/catalog", "/guide", "/news", "/search", "/about", "/contact")):
            continue
        full = BASE + href
        if is_product_url_for_brand(full, brand):
            urls.append(full)
    seen, unique = set(), []
    for u in urls:
        if u not in seen:
            unique.append(u); seen.add(u)
    return unique

def find_next(soup: BeautifulSoup) -> bool:
    if soup.find("a", attrs={"rel": lambda v: isinstance(v, str) and "next" in v.lower()}):
        return True
    for a in soup.select("a[aria-label]"):
        label = squash(a.get("aria-label"))
        if label and "next" in label.lower():
            return True
    for a in soup.select("a"):
        t = squash(a.get_text())
        if t and t.lower() in {"next", "next page", "›", "→"}:
            return True
    return False

def brand_listing_candidates(brand: str) -> List[str]:
    slug = slug_brand(brand)
    return [
        f"{BASE}/{slug}-running-shoes",
        f"{BASE}/{slug}-shoes",
        f"{CATALOG}?brand={slug}&brand={quote_plus(brand)}",
    ]

def choose_brand_base(brand: str, debug: bool = False) -> Optional[str]:
    best, best_count = None, 0
    for base in brand_listing_candidates(brand):
        html = fetch_html(base, debug=debug)
        if not html:
            continue
        count = len(parse_listing_urls(html, brand))
        if count > best_count:
            best, best_count = base, count
    if debug and best:
        print(f"[brand] using listing base: {best} (found {best_count} links on page 1)")
    return best

def crawl_listing(brand: str, max_pages: int, cap: int, debug: bool = False) -> List[str]:
    base = choose_brand_base(brand, debug=debug)
    if not base:
        return []
    urls: List[str] = []
    for page in range(1, max_pages + 1):
        url = base if page == 1 else f"{base}?page={page}"
        html = fetch_html(url, debug=debug)
        if not html:
            break
        page_urls = parse_listing_urls(html, brand)
        if not page_urls:
            break
        for u in page_urls:
            if u not in urls:
                urls.append(u)
                if len(urls) >= cap:
                    return urls
        if not find_next(BeautifulSoup(html, "html.parser")):
            break
        time.sleep(0.5)  # polite pause
    return urls

# ------------------------ Product parsing ------------------------

PRICE_RE = re.compile(r"[$£€]\s?\d[\d,]*(?:\.\d{2})?")
WEIGHT_TXT = re.compile(r"[Ww]eight[:\s]+(.+)")
DROP_TXT   = re.compile(r"[Dd]rop[:\s]+(.+)")


def pick_label(soup: BeautifulSoup, keys: List[str]) -> Dict[str, Optional[str]]:
    """Structured specs from <dt>/<dd> and tables. No prose fallback for 'Plate'."""
    want = {k.lower(): None for k in keys}

    # Definition lists
    for dt in soup.find_all("dt"):
        key = (squash(dt.get_text()) or "").lower()
        if key in want:
            dd = dt.find_next_sibling("dd")
            if dd:
                want[key] = squash(dd.get_text())

    # Tables
    for tr in soup.select("tr"):
        th, td = tr.find("th"), tr.find("td")
        if not th or not td:
            continue
        key = (squash(th.get_text()) or "").lower()
        if key in want and not want[key]:
            want[key] = squash(td.get_text())

    # Gentle fallbacks ONLY for weight/drop (these appear in prose sometimes)
    def first(pat: re.Pattern) -> Optional[str]:
        el = soup.find(string=pat)
        if el:
            m = pat.search(el)
            if m:
                return squash(m.group(1))
        return None

    if "weight" in want and not want["weight"]:
        want["weight"] = first(WEIGHT_TXT)
    if "drop" in want and not want["drop"]:
        want["drop"] = first(DROP_TXT)

    return want


def extract_page_brand(soup: BeautifulSoup) -> Optional[str]:
    # JSON-LD Product.brand -> specs row fallback
    for s in soup.select("script[type='application/ld+json']"):
        try:
            data = json.loads(s.string or "")
        except Exception:
            continue
        objs = data if isinstance(data, list) else [data]
        for o in objs:
            if isinstance(o, dict) and o.get("@type") == "Product":
                b = o.get("brand")
                if isinstance(b, str):
                    return norm_brand(b)
                if isinstance(b, dict) and b.get("name"):
                    return norm_brand(str(b["name"]))
    for dt in soup.find_all("dt"):
        if (squash(dt.get_text()) or "").lower() == "brand":
            dd = dt.find_next_sibling("dd")
            if dd:
                v = squash(dd.get_text())
                if v:
                    return norm_brand(v)
    return None


def parse_product(url: str, target_brand: str) -> Optional[Dict[str, Optional[str]]]:
    html = fetch_html(url)
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")

    page_brand = extract_page_brand(soup) or target_brand
    disp_brand = norm_brand(target_brand)

    # Model: <h1> else <title>; strip brand prefix and "review"
    h1 = soup.find("h1")
    model = squash(h1.get_text()) if h1 else None
    if not model:
        t = soup.find("title")
        model = squash(t.get_text()) if t else None
    if not model:
        return None
    model = re.sub(rf"^{re.escape(disp_brand)}\s*[:\-]?\s*", "", model, flags=re.I).strip()
    model = re.sub(r"\breview\b", "", model, flags=re.I).strip()

    specs = pick_label(soup, ["Weight", "Drop", "Plate"])
    plate_raw = specs.get("plate")
    plate = first_sentence(plate_raw) if plate_raw else "none"

    # Price (best-effort)
    price = None
    for el in soup.select("[class*='price'], [data-test*='price'], div, span"):
        txt = squash(el.get_text()) or ""
        m = PRICE_RE.search(txt)
        if m:
            price = m.group(0)
            break

    return {
        "brand": page_brand,
        "model": model,
        "price": price,
        "weight": specs.get("weight"),
        "drop": specs.get("drop"),
        "plate": plate,
        "url": url,
    }

# ------------------------ Data quality ------------------------

PRICE_OK = re.compile(r"^[$£€]\s?\d[\d,]*(?:\.\d{2})?$")
WEIGHT_OK = re.compile(r"^\s*\d+(?:\.\d+)?\s*oz\b.*$", re.I)
DROP_OK   = re.compile(r"^\s*\d+(?:\.\d+)?\s*mm\b.*$", re.I)

def valid(rec: Dict[str, Optional[str]], target_brand: str) -> bool:
    if norm_brand(rec.get("brand", "") or "") != norm_brand(target_brand):
        return False
    if not rec.get("model"):
        return False
    if not (rec.get("url", "") or "").startswith(BASE + "/"):
        return False
    if rec.get("price") and not PRICE_OK.match(rec["price"] or ""):
        return False
    if rec.get("weight") and not WEIGHT_OK.match(rec["weight"] or ""):
        return False
    if rec.get("drop") and not DROP_OK.match(rec["drop"] or ""):
        return False
    return True

# ------------------------ UPC (GTIN) ------------------------

def simple(s: str) -> str:
    s = s.lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()

def upcitemdb_gtin(brand: str, model: str, debug: bool = False) -> Optional[str]:
    """Return EAN/GTIN or None; stop further calls on 403/429 and after MAX_UPC_CALLS."""
    global _UPC_AVAILABLE, _UPC_CALLS
    if not _UPC_AVAILABLE:
        return None
    if _UPC_CALLS >= MAX_UPC_CALLS:
        if debug:
            print("[upc] call cap reached; disabling for this run")
        _UPC_AVAILABLE = False
        return None

    brand_n = norm_brand(brand)
    base = f"{brand_n} {model}"
    queries = [base, f"{base} running shoes"]
    offsets = [0]

    model_tokens = set([t for t in simple(model).split() if len(t) >= 2])

    best_ean, best_score = None, 0.0
    for q in queries:
        for off in offsets:
            if not _UPC_AVAILABLE:
                return best_ean
            resp = http_get_with_status(UPC_SEARCH, params={"s": q, "offset": off}, label="upc" if debug else "")
            _UPC_CALLS += 1
            time.sleep(0.25)
            if resp is None:
                continue
            if resp.status_code in (403, 429):
                if debug:
                    print(f"[upc] disabling (status {resp.status_code})")
                _UPC_AVAILABLE = False
                return best_ean
            if resp.status_code != 200:
                continue
            try:
                items = (resp.json() or {}).get("items") or []
            except ValueError:
                continue
            for it in items:
                ean = str(it.get("ean") or "")
                if not ean.isdigit():
                    continue
                cand_brand = norm_brand(str(it.get("brand") or ""))
                title_tokens = set(simple(str(it.get("title") or "")).split())
                brand_ok = (
                    cand_brand.lower() == brand_n.lower()
                    or brand_n.lower() in cand_brand.lower()
                    or cand_brand.lower() in brand_n.lower()
                )
                if not brand_ok:
                    continue
                overlap = len(model_tokens & title_tokens)
                if overlap < 2:
                    continue
                score = overlap + (0.5 if len(ean) >= 13 else 0.0)
                if score > best_score:
                    best_score, best_ean = score, ean
    return best_ean

# ------------------------ Main ETL ------------------------

def run(brand: str, max_items: int, pages: int, debug: bool = False, no_upc: bool = False, no_ai: bool = False, ai_workers: int = 4) -> pd.DataFrame:
    brand_disp = norm_brand(brand)
    urls = crawl_listing(brand_disp, max_pages=pages, cap=max_items * 2, debug=debug)

    rows: List[Dict[str, Optional[str]]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(parse_product, u, brand_disp) for u in urls[: max_items * 2]]
        for fut in as_completed(futures):
            item = fut.result()
            if item:
                rows.append(item)

    # Deduplicate and validate
    seen, deduped = set(), []
    for r in rows:
        key = (norm_brand(r["brand"] or "").lower(), (r["model"] or "").lower())
        if key not in seen:
            deduped.append(r); seen.add(key)
    cleaned = [r for r in deduped if valid(r, brand_disp)][:max_items]

    # DataFrame (RAW)
    df = pd.DataFrame(cleaned, columns=["brand", "model", "price", "weight", "drop", "plate", "url"])
    for col in ["brand", "model", "price", "weight", "drop", "plate"]:
        if col in df.columns:
            df[col] = df[col].astype("string").str.strip()

    # --- Save RAW dataset BEFORE any enrichment ---
    raw_out = f"runrepeat_{slug_brand(brand_disp)}_raw.csv"
    df.to_csv(raw_out, index=False)
    print(f"Wrote raw dataset to {raw_out}")

    # ---- GTIN via UPCitemdb ----
    if no_upc:
        df.insert(df.columns.get_loc("url"), "gtin", pd.Series(["n/a"] * len(df), dtype="string"))
    else:
        gtins: List[str] = []
        for _, row in df.iterrows():
            g = upcitemdb_gtin(row["brand"], row["model"], debug=debug)
            gtins.append(g if g else "n/a")
        df.insert(df.columns.get_loc("url"), "gtin", pd.Series(gtins, dtype="string"))

    # ---- Use case via DeepSeek (all logic inside deepseek_enrichment.py) ----
    if no_ai:
        df.insert(df.columns.get_loc("url"), "use case", pd.Series(["n/a"] * len(df), dtype="string"))
    else:
        df = dse.enrich_use_case_on_df(
            df,
            api_key=None,              # read DEEPSEEK_API_KEY inside the module (or pass your key here)
            concurrency=ai_workers,    # tune parallelism
            debug=debug,
        )

    # Tidy column order and SAVE ENRICHED dataset
    cols = ["brand", "model", "price", "weight", "drop", "plate", "gtin", "use case", "url"]
    df = df.reindex(columns=[c for c in cols if c in df.columns])

    out = f"runrepeat_{slug_brand(brand_disp)}_enriched.csv"
    df.to_csv(out, index=False)
    print(f"Wrote enriched dataset to {out}")
    return df

# ------------------------ CLI ------------------------

if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="RunRepeat brand scraper -> CSVs (raw + enriched)")
    ap.add_argument("--brand", required=True, help="e.g. 'ASICS', 'HOKA', 'Nike'")
    ap.add_argument("--max", type=int, default=20, help="max shoes to output (default 20)")
    ap.add_argument("--pages", type=int, default=6, help="max listing pages to scan (default 6)")
    ap.add_argument("--debug", action="store_true", help="print progress logs")
    ap.add_argument("--no-upc", action="store_true", help="skip UPCitemdb lookups")
    ap.add_argument("--no-ai", action="store_true", help="skip DeepSeek enrichment")
    ap.add_argument("--ai-workers", type=int, default=4, help="DeepSeek concurrency (default 4)")
    args = ap.parse_args()

    run(
        args.brand,
        args.max,
        args.pages,
        debug=args.debug,
        no_upc=args.no_upc,
        no_ai=args.no_ai,
        ai_workers=max(1, args.ai_workers),
    )
