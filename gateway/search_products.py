from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import httpx

from models import ProductCard
from search_filters import (
    DEFAULT_FILTERS,
    SearchFilters,
    build_query_text,
    matches_filters,
)
from pricing import DEFAULT_VAT_RATE

log = logging.getLogger("brainstorm.search_products")

# Basi per ricostruire gli URL immagine relativi (Eurocom dà path relativo).
IMAGE_BASE: dict[str, str] = {
    "eurocom": "https://www.eurocomdistribuzione.it",
    "alongi": "https://b2b.alongidistribuzione.it",
    "edm": "https://b2b.edmelettrodomestici.it",
    "larivendita": "https://www.larivendita.com",
}

DEFAULT_SEARCH_TIMEOUT = 45.0

# Etrae la classe energetica da "Classe Energetica C" oppure "Classe E".
_ENERGY_CLASS_RE = re.compile(r"classe\s+(?:energetica\s+)?([A-Z+]+)", re.IGNORECASE)
# Misura in cm ("45 cm", "45cm").
_MEASURE_CM_RE = re.compile(r"\b(\d{1,2})\s*cm\b", re.IGNORECASE)
# Numero di coperti ("10 Coperti").
_CAPACITY_RE = re.compile(r"\b(\d+)\s*(?:coperti|coperto)\b", re.IGNORECASE)


def _normalize_net_price(item: dict) -> float | None:
    """Prezzo netto del fornitore.

    `price_excl_vat` quando > 0 (affidabile ovunque), altrimenti `price_incl_vat / 1.22`.
    Ritorna None se non c'è prezzo utilizzabile.
    """
    excl = item.get("price_excl_vat") or 0
    if excl > 0:
        return float(excl)
    incl = item.get("price_incl_vat") or 0
    if incl > 0:
        return round(incl / 1.22, 2)
    return None


def _extract_energy(text: str) -> str:
    m = _ENERGY_CLASS_RE.search(text)
    return m.group(1).upper() if m else ""


def _extract_measures(text: str) -> str:
    m = _MEASURE_CM_RE.search(text)
    return f"{m.group(1)} cm" if m else ""


def _extract_capacity(text: str) -> str:
    m = _CAPACITY_RE.search(text)
    return f"{m.group(1)} coperti" if m else ""


def _build_image_url(supplier: str, image_url: str) -> str:
    """Ricostruisce un URL immagine assoluto (Eurocom dà path relativo)."""
    if not image_url:
        return ""
    if image_url.startswith("http"):
        return image_url
    if image_url.startswith("/"):
        base = IMAGE_BASE.get(supplier.lower())
        if base:
            return base.rstrip("/") + image_url
    return image_url


def transform_items(items: list[dict], limit: int) -> list[ProductCard]:
    """Trasforma gli articoli grezzi dell'aggregatore in ProductCard ordinate per prezzo netto.

    Pura e testabile offline: filtra senza prezzo, ordina per netto crescente,
    estrai metati dal testo, costruisci la scheda con il prezzo de vendita.
    """
    cards: list[ProductCard] = []
    for item in items:
        net = _normalize_net_price(item)
        if not net or net <= 0:
            continue
        supplier = (item.get("supplier") or "").lower()
        title = (item.get("title") or "").strip()
        text_for_parse = f"{title} {item.get('description') or ''}"
        card_id = str(item.get("sku") or item.get("id") or title)
        card = ProductCard.from_price(
            id=card_id,
            name=title,
            net_cost=net,
            markup=0.30,
            vat_rate=DEFAULT_VAT_RATE,
            supplier=supplier,
            image_url=_build_image_url(supplier, item.get("image_url") or ""),
            measures=_extract_measures(text_for_parse),
            energy_class=_extract_energy(text_for_parse),
            capacity=_extract_capacity(text_for_parse),
            url=item.get("url") or "",
        )
        cards.append(card)

    cards.sort(key=lambda c: c.net_cost)
    return cards[:limit]


@dataclass
class SearchResult:
    cards: list[ProductCard]
    total_found: int          # prodotti validi trovati (prima del limit)
    query: str
    suppliers_hit: list[str] = field(default_factory=list)


async def run_search(
    query: str,
    limit: int = 3,
    suppliers: str = "all",
    filter_accessories: bool = True,
    filters: SearchFilters | None = None,
    base_url: str = "http://localhost:8767",
    timeout: float = DEFAULT_SEARCH_TIMEOUT,
) -> SearchResult:
    """Cerca sui fornitori, normalizza, ordina per prezzo, restituisce le top N schede.

    `filters` (Passo 9): marche include/escludi e capenza. L'aggregatore :8767 non
    ha filtri strutturati, quindi i termini dei filtri accrescono il query testo
    (matching nel testo libero) e include/escludi/capenza si applicano a valle sui
    risultati. L'ordinamento resta SEMPRE prezzo netto crescente.
    """
    do_filter = filters or DEFAULT_FILTERS
    search_query = build_query_text(query, do_filter)
    # Se ci sono filtri strutturali, chiedere PIU' candidati all'aggregatore:
    # col limit=3 nudo, i 3 piu' economici filtrati via (marca/capenza) lasciavano
    # zero risultati anche quando il prodotto valido esisteva (finding #17.5).
    fetch_limit = max(limit * 4, 15) if not do_filter.is_empty else limit
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=5.0)) as client:
        params = {
            "supplier": suppliers,
            "query": search_query,
            "limit": fetch_limit,
            "filter": "true" if filter_accessories else "false",
        }
        resp = await client.get(f"{base_url}/search", params=params)
        resp.raise_for_status()
        data = resp.json()

    items: list[dict] = []
    suppliers_hit: list[str] = []
    for supplier, items_list in (data.get("results") or {}).items():
        if items_list:
            suppliers_hit.append(supplier)
        items.extend(items_list or [])

    # Passo 9: filtra gli articles grezzi (marca include/escludi, capenza).
    if not do_filter.is_empty:
        items = [it for it in items if matches_filters(it, do_filter)]

    valid_count = sum(1 for it in items if (_normalize_net_price(it) or 0) > 0)
    cards = transform_items(items, limit)
    return SearchResult(cards=cards, total_found=valid_count, query=query, suppliers_hit=suppliers_hit)
