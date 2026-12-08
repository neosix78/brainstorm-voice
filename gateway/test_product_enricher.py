"""Test per product_enricher (Modalità Cliente, Passo 5a — arricchimento background).

Il fetch HTML è mockato (patch di `_fetch_text`): nessun accesso alla rete.
Eseguire da gateway_:  .venv/bin/python test_product_enricher.py
"""

import asyncio
from unittest.mock import AsyncMock, patch

from models import ProductCard
from product_enricher import enrich_card, enrich_cards

HTML = """<html><body>
<img src="/images/prodotto.jpg" />
<p>Lavastoviglie 45cm, Classe Energetica A, 10 coperti, 49 litri, 49 dB</p>
</body></html>"""


def test_enrich_completa_campi_mancanti():
    card = ProductCard(id="X", name="Lavastoviglie", url="https://example.com/prodotto")
    with patch("product_enricher._fetch_text", new=AsyncMock(return_value=HTML)):
        result = asyncio.run(enrich_card(card))
    assert result.energy_class == "A"
    assert result.measures == "45 cm"
    assert result.capacity == "10 coperti"
    # url relativo ricostruito con urljoin
    assert result.image_url == "https://example.com/images/prodotto.jpg"


def test_enrich_non_sovrascrive_dati_prenti():
    card = ProductCard(id="X", name="L", energy_class="E", measures="45 cm", url="https://example.com/p")
    with patch("product_enricher._fetch_text", new=AsyncMock(return_value=HTML)):
        result = asyncio.run(enrich_card(card))
    # E non A, "45 cm" non modificato
    assert result.energy_class == "E"
    assert result.measures == "45 cm"


def test_enrich_fetch_fallito_torna_invariata():
    card = ProductCard(id="X", name="L", url="https://example.com/p")
    with patch("product_enricher._fetch_text", new=AsyncMock(return_value=None)):
        result = asyncio.run(enrich_card(card))
    assert result == card


def test_enrich_url_vuota_torna_invariata():
    card = ProductCard(id="X", name="L")  # url == ""
    assert asyncio.run(enrich_card(card)) == card


def test_enrich_niente_nuovo_torna_invariata():
    # html senza nulla di utile
    html_vuoto = "<html><body>test senza dati</body></html>"
    card = ProductCard(id="X", name="L", url="https://example.com/p")
    with patch("product_enricher._fetch_text", new=AsyncMock(return_value=html_vuoto)):
        result = asyncio.run(enrich_card(card))
    assert result == card


def test_enrich_cards_mantiene_ordine():
    cards = [ProductCard(id=str(i), name=f"n{i}", url="https://e.com/p") for i in range(3)]
    with patch("product_enricher._fetch_text", new=AsyncMock(return_value=HTML)):
        result = asyncio.run(enrich_cards(cards))
    assert [c.id for c in result] == ["0", "1", "2"]  # ordine preservato
    assert all(c.energy_class == "A" for c in result)


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"ok: {fn.__name__}")
    print(f"\nTutti i test superati ({len(tests)}.).")
