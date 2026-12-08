"""Passo 9 — test dei filtri vocali (search_filters + run_search con filtri)."""

import asyncio
import json

import pytest

from search_filters import (
    SearchFilters,
    build_query_text,
    clean_query,
    extract_search_filters,
    matches_filters,
    parse_capacity,
)
from search_products import run_search


# ---------------------------------------------------------------------------
# parse_capacity
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text,expected",
    [
        ("Lavastoviglio 120 coperti A+", 120),
        ("8 Coperti compatti", 8),
        ("Frigorifero 445 L", None),  # litri != coperti
        ("Niente capenza", None),
    ],
)
def test_parse_capacity(text, expected):
    assert parse_capacity(text) == expected


# ---------------------------------------------------------------------------
# matches_filters
# ---------------------------------------------------------------------------

def test_matches_exclude_brand():
    f = SearchFilters(exclude_brands=["Xiaomi"])
    assert matches_filters({"brand": "Xiaomi", "title": "Smartphone"}, f) is False
    assert matches_filters({"brand": "Samsung", "title": "Smartphone"}, f) is True


def test_matches_include_brand():
    f = SearchFilters(include_brands=["Samsung"])
    assert matches_filters({"brand": "Samsung Galaxy S23"}, f) is True
    assert matches_filters({"brand": "Apple", "title": "iPhone"}, f) is False


def test_matches_min_capacity():
    f = SearchFilters(min_capacity_cups=120)
    assert matches_filters({"title": "Lavastoviglio 90 coperti"}, f) is False
    assert matches_filters({"title": "Lavastoviglio 120 coperti"}, f) is True
    assert matches_filters({"title": "Lavastoviglio 135 coperti"}, f) is True


def test_matches_empty_always_true():
    assert matches_filters({"brand": "Xiaomi", "title": "x"}, SearchFilters()) is True


def test_matches_combined():
    f = SearchFilters(exclude_brands=["Xiaomi"], include_brands=["Bosch"], min_capacity_cups=100)
    assert matches_filters({"brand": "Bosch", "title": "Lavastoviglio 120 coperti"}, f) is True
    assert matches_filters({"brand": "Xiaomi", "title": "Lavastoviglio 120 coperti"}, f) is False
    assert matches_filters({"brand": "Samsung", "title": "Lavastoviglio 120 coperti"}, f) is False
    assert matches_filters({"brand": "Bosch", "title": "Lavastoviglio 90 coperti"}, f) is False


# ---------------------------------------------------------------------------
# build_query_text
# ---------------------------------------------------------------------------

def test_build_query_appends_filter_terms():
    q = build_query_text(
        "lavastoviglio",
        SearchFilters(min_capacity_cups=120, include_brands=["Samsung"], tier="migliori"),
    )
    assert "lavastoviglio" in q
    assert "Samsung" in q
    assert "120 coperti" in q
    assert "migliori" in q


def test_build_query_no_dupe_when_empty():
    assert build_query_text("smartphone", SearchFilters()) == "smartphone"


# ---------------------------------------------------------------------------
# clean_query
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,key_terms",
    [
        ("cercami una lavastoviglio da 120 coperti ma non Xiaomi per favore",
         ["lavastoviglio", "120", "coperti", "xiaomi"]),
        ("fammi uno smartphone solo Samsung di quelli migliori",
         ["smartphone", "samsung", "migliori"]),
        ("voglio un monitor 27 pollici", ["monitor", "27", "pollici"]),
        ("dammi una lavastoviglio", ["lavastoviglio"]),
        ("lavastoviglio 120 coperti", ["lavastoviglio", "120", "coperti"]),
        ("mi servirebbe un frigo no frost", ["frigo", "no", "frost"]),
        ("fammi una lista della spesa", ["lista", "spesa"]),
    ],
)
def test_clean_query_keeps_key_terms(raw, key_terms):
    got = clean_query(raw).lower()
    for term in key_terms:
        assert term in got, f"termine {term!r} perduto in {got!r}"
    for word in ("cercami", "voglio", "dammi", "mi servirebbe", "per favore",
                 "fammi", "uno", "una", "solo", "della", "quelli"):
        assert word not in got, f"filler {word!r} rimasto in {got!r}"


def test_clean_query_idempotent():
    q = clean_query("lavastoviglio 120 coperti")
    assert clean_query(q) == q


def test_clean_query_preserves_numbers_and_brands():
    assert "120" in clean_query("lavastoviglio 120 coperti")
    assert "samsung" in clean_query("uno smartphone samsung")
    assert "27" in clean_query("monitor 27 pollici")


# ---------------------------------------------------------------------------
# extract_search_filters (LLM via fake complete)
# ---------------------------------------------------------------------------

class _FakeProvider:
    """Simula Provider.complete: restituisce JSON a seconda dell'input utente."""

    def __init__(self, script):
        self.script = script  # dict: substring -> risposta JSON/text

    async def __call__(self, system_prompt, user_prompt, max_tokens=90):
        for key, value in self.script.items():
            if key in user_prompt:
                return value
        raise RuntimeError("modello irreponsivo")


def test_extract_excludes_brand_and_capacity():
    async def _coro():
        provider = _FakeProvider(
            {"Xiaomi": 'Suggerimento:\n{"query":"lavastoviglio","exclude_brands":["Xiaomi"],"min_capacity_cups":120}'}
        )
        _q, f = await extract_search_filters(
            "cercami una lavastoviglio ma non Xiaomi, almeno 120 coperti", provider
        )
        assert "Xiaomi" in f.exclude_brands
        assert f.min_capacity_cups == 120

    asyncio.run(_coro())


def test_extract_includes_and_tier():
    async def _coro():
        provider = _FakeProvider(
            {"Samsung": json.dumps({"query": "smartphone", "include_brands": ["Samsung"], "tier": "migliori"})}
        )
        _q, f = await extract_search_filters("uno smartphone solo Samsung di quelli migliori", provider)
        assert f.include_brands == ["Samsung"]
        assert f.tier == "migliori"

    asyncio.run(_coro())


def test_extract_fallback_on_error():
    async def _coro():
        provider = _FakeProvider({})  # lancia sempre
        q, f = await extract_search_filters("qualunque cosa", provider)
        assert f.is_empty
        assert q == "qualunque cosa"  # testo originale mantenuto

    asyncio.run(_coro())


def test_extract_handles_messy_json():
    async def _coro():
        # Il modello annuncia il JSON con del testo attorno: va parsato lo stesso.
        provider = _FakeProvider(
            {"coperti": "Certo! filtri: {\"min_capacity_cups\": 90} "}
        )
        _q, f = await extract_search_filters("voglio una lavastoviglio da 90 coperti", provider)
        assert f.min_capacity_cups == 90

    asyncio.run(_coro())


# ---------------------------------------------------------------------------
# run_search con filtri (mock dell'aggregatore via httpx)
# ---------------------------------------------------------------------------

def test_run_search_applies_result_side_filter(monkeypatch):
    """La ricerca con exclude marca scarta gli articoli non corrispondenti,
    ordinando comunque per prezzo crescente."""
    fake_response = {
        "results": {
            "eurocom": [
                {"supplier": "eurocom", "brand": "Samsung", "title": "Lavastoviglio 90 coperti", "price_excl_vat": 300},
                {"supplier": "eurocom", "brand": "Xiaomi", "title": "Forno 45cm", "price_excl_vat": 100},
                {"supplier": "eurocom", "brand": "Bosch", "title": "Lavastoviglio 130 coperti", "price_excl_vat": 200},
            ]
        }
    }

    async def _fake_get(url, params=None):
        class _Resp:
            def json(self):
                return fake_response

            def raise_for_status(self):
                pass

        return _Resp()

    import httpx

    monkeypatch.setattr(httpx.AsyncClient, "get", lambda self, *a, **k: _fake_get(None))

    result = asyncio.run(
        run_search(
            "lavastoviglio", limit=3, suppliers="all", filters=SearchFilters(exclude_brands=["Xiaomi"])
        )
    )
    brands = [c.name for c in result.cards]
    assert "Xiaomi" not in brands
    # ordinamento prezzo crescente tra i rimanenti
    assert [c.net_cost for c in result.cards] == sorted(c.net_cost for c in result.cards)
    assert all("Xiaomi" not in b for b in brands)
