"""Test per il contratto dati ProductCard (Modalità Cliente, Passo 2).

Eseguire da gateway_:  .venv/bin/python test_models.py
"""

from models import ProductCard, FIELDS
from pricing import calculate_sell_price


def test_fields_completi():
    assert set(FIELDS) == {
        "id", "name", "image_url", "measures", "capacity",
        "energy_class", "net_cost", "gross_price", "url", "supplier",
    }


def test_to_dict_forma():
    c = ProductCard(
        id="LAV-45", name="Lavastoviglie", net_cost=300.0, gross_price=475.8,
        measures="45 cm", capacity="13 settle", energy_class="A", supplier="Eurocom",
    )
    d = c.to_dict()
    assert d["id"] == "LAV-45"
    assert d["net_cost"] == 300.0
    assert d["gross_price"] == 475.8
    assert d["supplier"] == "Eurocom"
    # tutti i campi presenti
    assert set(d.keys()) == set(FIELDS)


def test_roundtrip_dict():
    c = ProductCard(id="X", name="Y", net_cost=440.0, gross_price=707.6)
    assert ProductCard.from_dict(c.to_dict()) == c


def test_from_price_300():
    c = ProductCard.from_price(id="L", name="L", net_cost=300.0)
    assert c.net_cost == 300.0
    assert c.gross_price == 475.8


def test_from_price_440():
    c = ProductCard.from_price(id="L2", name="L2", net_cost=440.0)
    assert c.gross_price == 707.6


def test_from_price_vat_custom():
    c = ProductCard.from_price(id="Z", name="Z", net_cost=100.0, vat_rate=0.10)
    assert c.gross_price == 143.0


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"ok: {fn.__name__}")
    print(f"\nTutti i test superati ({len(tests)}.).")
