from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import replace
from urllib.parse import urljoin

import httpx

from models import ProductCard

log = logging.getLogger("brainstorm.product_enricher")

# Regex per arricchimento da HTML (heuristiche, robuste se non trovano nulla).
_ENERGY_CLASS_RE = re.compile(r"classe\s+(?:energetica\s+)?([A-Z+]+)", re.IGNORECASE)
_MEASURE_CM_RE = re.compile(r"\b(\d{1,2})\s*cm\b", re.IGNORECASE)
_MEASURE_KG_RE = re.compile(r"\b(\d{1,2})\s*kg\b", re.IGNORECASE)
_CAPACITY_RE = re.compile(r"\b(\d+)\s*(?:coperti|coperto)\b", re.IGNORECASE)
_CAPACITY_L_RE = re.compile(r"\b(\d+)\s*(?:litri|L)\b", re.IGNORECASE)
_IMG_RE = re.compile(r'(?:src|data-src)\s*=\s*["\']([^"\']+\.(?:jpg|jpeg|png|webp))', re.IGNORECASE)

DEFAULT_ENRICH_TIMEOUT = 8.0
DEFAULT_MAX_CONCURRENT = 4


def _extract_energy(html: str) -> str:
    m = _ENERGY_CLASS_RE.search(html)
    return m.group(1).upper() if m else ""


def _extract_measures(html: str) -> str:
    m = _MEASURE_CM_RE.search(html)
    if m:
        return f"{m.group(1)} cm"
    m = _MEASURE_KG_RE.search(html)
    return f"{m.group(1)} kg" if m else ""


def _extract_capacity(html: str) -> str:
    m = _CAPACITY_RE.search(html)
    if m:
        return f"{m.group(1)} coperti"
    m = _CAPACITY_L_RE.search(html)
    return f"{m.group(1)} litri" if m else ""


def _extract_image(html: str, base_url: str) -> str:
    m = _IMG_RE.search(html)
    if not m:
        return ""
    href = m.group(1)
    if href.startswith("http"):
        return href
    return urljoin(base_url, href)


async def _fetch_text(client: httpx.AsyncClient, url: str, timeout: float) -> str | None:
    try:
        resp = await client.get(url, follow_redirects=True, timeout=httpx.Timeout(timeout, connect=3.0))
        resp.raise_for_status()
        return resp.text
    except Exception as exc:
        log.warning("enrich fetch fallito %s: %s", url, exc)
        return None


async def enrich_card(card: ProductCard, timeout: float = DEFAULT_ENRICH_TIMEOUT) -> ProductCard:
    """Completa i campi MANCANTI di una card fetchando la pagina prodotto.

    Non sovrascrive mai un dato già presente: usa solo ciò che manca.
    Se non trova nulla di nuovo, restituisce la card invariata.
    """
    if not card.url:
        return card

    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=3.0)) as client:
        html = await _fetch_text(client, card.url, timeout)

    if not html:
        return card

    new_energy = card.energy_class or _extract_energy(html)
    new_measures = card.measures or _extract_measures(html)
    new_capacity = card.capacity or _extract_capacity(html)
    new_image = card.image_url or _extract_image(html, card.url)

    if (new_energy == card.energy_class and new_measures == card.measures
            and new_capacity == card.capacity and new_image == card.image_url):
        return card  # nulla di nuovo da segnalare

    return replace(
        card,
        energy_class=new_energy,
        measures=new_measures,
        capacity=new_capacity,
        image_url=new_image,
    )


async def enrich_cards(
    cards: list[ProductCard],
    timeout: float = DEFAULT_ENRICH_TIMEOUT,
    max_concurrent: int = DEFAULT_MAX_CONCURRENT,
) -> list[ProductCard]:
    """Arricchisce le card in parallelo, mantenendo l'ordine.

    Ritorna la lista delle card arricchite (solo quelle cambiate differiscono dall'input).
    """
    semaphore = asyncio.Semaphore(max_concurrent)

    async def _one(card: ProductCard) -> ProductCard:
        async with semaphore:
            return await enrich_card(card, timeout=timeout)

    return await asyncio.gather(*(_one(c) for c in cards))
