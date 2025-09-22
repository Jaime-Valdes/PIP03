# deepseek_enrichment.py
# -*- coding: utf-8 -*-

from __future__ import annotations

import os
import re
import time
import json
import random
from typing import Dict, Optional, Tuple, List
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

# Optional: auto-load .env if python-dotenv is installed (nice DX, no hard dep)
try:
    from dotenv import load_dotenv  # type: ignore
    load_dotenv()
except Exception:
    pass

# Read your key securely from environment
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")

# OpenAI-compatible endpoint / model (these are NOT secrets)
DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"

ALLOWED_CLASSES = [
    "recovery run",
    "long run",
    "tempo run",
    "track workout",
    "race day",
]

NORMALIZE_MAP = {
    "recovery": "recovery run",
    "easy": "recovery run",
    "easy day": "recovery run",
    "long": "long run",
    "long easy": "long run",
    "tempo": "tempo run",
    "threshold": "tempo run",
    "track": "track workout",
    "intervals": "track workout",
    "interval": "track workout",
    "race": "race day",
    "raceday": "race day",
    "race-day": "race day",
}

RETRY_LIMIT = 4
BACKOFF_BASE = 0.6
JITTER = (0.0, 0.35)
CONNECT_TIMEOUT, READ_TIMEOUT = 6, 18


def _s(x: Optional[str]) -> str:
    return (x or "").strip()


def _norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _normalize_label(raw: str) -> Optional[str]:
    t = _norm_space(raw).lower().strip(" .,:;\"'`“”’()-")
    if t in ALLOWED_CLASSES:
        return t
    if t in NORMALIZE_MAP:
        return NORMALIZE_MAP[t]
    for k, v in NORMALIZE_MAP.items():
        if re.search(rf"\b{k}\b", t):
            return v
    for v in ALLOWED_CLASSES:
        if re.search(rf"\b{re.escape(v)}\b", t):
            return v
    return None


def _build_payload(brand: str, model: str, weight: str, drop: str, plate: str, price: str, url: str) -> Dict:
    sys = (
        "You are a running shoe expert. Classify the shoe's optimal use case as exactly one "
        "of the following strings:\n"
        "- recovery run\n- long run\n- tempo run\n- track workout\n- race day\n\n"
        "Rules:\n"
        "• Output ONLY one of the five strings. No explanations.\n"
        "• Consider: weight, drop, plate (carbon or not), typical intent.\n"
        "• If unsure, choose the most reasonable category.\n"
    )
    user = (
        "Classify the optimal use case for this running shoe.\n"
        f"brand: {_s(brand)}\n"
        f"model: {_s(model)}\n"
        f"weight: {_s(weight)}\n"
        f"drop: {_s(drop)}\n"
        f"plate: {_s(plate)}\n"
        f"price: {_s(price)}\n"
        f"source: {_s(url)}\n\n"
        "Return exactly one label:\n"
        "recovery run | long run | tempo run | track workout | race day"
    )
    return {
        "model": DEEPSEEK_MODEL,
        "temperature": 0,
        "max_tokens": 8,
        "messages": [
            {"role": "system", "content": sys},
            {"role": "user", "content": user},
        ],
    }


def _deepseek_call(payload: Dict, label: str = "", api_key: Optional[str] = None) -> Optional[str]:
    key = (api_key or DEEPSEEK_API_KEY or "").strip()
    if not key:
        print("[ai] DEEPSEEK_API_KEY not set; skipping.")
        return None

    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    for attempt in range(RETRY_LIMIT):
        try:
            if label:
                print(f"[ai] {label} {attempt+1}/{RETRY_LIMIT}")
            r = requests.post(
                DEEPSEEK_API_URL,
                headers=headers,
                data=json.dumps(payload),
                timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
            )
            if r.status_code in (401, 403, 429):
                try:
                    msg = r.json()
                except Exception:
                    msg = r.text
                print(f"[ai] DeepSeek error {r.status_code}: {msg}")
                return None
            if r.status_code >= 500:
                time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*JITTER))
                continue
            if r.status_code != 200:
                try:
                    msg = r.json()
                except Exception:
                    msg = r.text
                print(f"[ai] Unexpected status {r.status_code}: {msg}")
                return None

            data = r.json()
            return (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
        except requests.RequestException:
            time.sleep(BACKOFF_BASE * (2 ** attempt) + random.uniform(*JITTER))
    return None


def classify_use_case_row(
    brand: str,
    model: str,
    weight: str,
    drop: str,
    plate: str,
    price: str,
    url: str,
    debug: bool = False,
    api_key: Optional[str] = None,
) -> str:
    """Return one allowed label, else 'n/a'."""
    payload = _build_payload(brand, model, weight, drop, plate, price, url)
    raw = _deepseek_call(payload, label="classify" if debug else "", api_key=api_key)
    if not raw:
        return "n/a"
    label = _normalize_label(raw)
    return label if label else "n/a"


def enrich_use_case_on_df(
    df,
    api_key: Optional[str] = None,
    concurrency: int = 4,
    debug: bool = False,
):
    """
    Adds a 'use case' column to the DataFrame using DeepSeek classification.
    - Reads API key from env var DEEPSEEK_API_KEY if not passed.
    - Caches by (brand, model) to avoid duplicate calls.
    """
    import pandas as pd  # local import

    key = (api_key or DEEPSEEK_API_KEY or "").strip()
    if not key:
        print("[ai] DEEPSEEK_API_KEY is missing; filling 'use case' with 'n/a'.")
        df["use case"] = "n/a"
        return df

    cache: Dict[Tuple[str, str], str] = {}
    tasks: List[int] = list(df.index)

    def _worker(idx: int) -> Tuple[int, str]:
        r = df.loc[idx]
        ck = (str(r.get("brand", "")).lower().strip(), str(r.get("model", "")).lower().strip())
        if ck in cache:
            return idx, cache[ck]
        label = classify_use_case_row(
            r.get("brand", "") or "",
            r.get("model", "") or "",
            r.get("weight", "") or "",
            r.get("drop", "") or "",
            r.get("plate", "") or "",
            r.get("price", "") or "",
            r.get("url", "") or "",
            debug=debug,
            api_key=key,
        )
        cache[ck] = label
        return idx, label

    results: Dict[int, str] = {}
    with ThreadPoolExecutor(max_workers=max(1, int(concurrency))) as pool:
        futs = [pool.submit(_worker, idx) for idx in tasks]
        for fut in as_completed(futs):
            idx, label = fut.result()
            results[idx] = label

    df["use case"] = [results.get(i, "n/a") for i in df.index]
    return df