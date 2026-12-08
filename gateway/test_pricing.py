"""Test autocontenuti per la regola di prezzo (Modalità Cliente).

Eseguire da gateway/:  .venv/bin/python test_pricing.py
"""

from pricing import calculate_sell_price, ceil_to_tens, MARKUP, DEFAULT_VAT_RATE


def test_ceil_to_tens():
    assert ceil_to_tens(0) == 0
    assert ceil_to_tens(10) == 10
    assert ceil_to_tens(11) == 20
    assert ceil_to_tens(571) == 580
    assert ceil_to_tens(572) == 580
    assert ceil_to_tens(575) == 580
    assert ceil_to_tens(579) == 580
    # per eccesso, NON per differenza: 104 -> 110 (non 100)
    assert ceil_to_tens(104) == 110


def test_esempio_lavastoviglie_300():
    p = calculate_sell_price(300.0, vat_rate=DEFAULT_VAT_RATE)
    assert p.net_markup == 390.0
    assert p.net_rounded == 390.0          # già alle decine
    assert p.vat_amount == 85.8
    assert p.gross_price == 475.8          # 390 * 1.22


def test_esempio_lavastoviglie_440():
    p = calculate_sell_price(440.0, vat_rate=DEFAULT_VAT_RATE)
    assert p.net_markup == 572.0
    assert p.net_rounded == 580.0          # arrotondato per eccesso
    assert p.gross_price == 707.6          # 580 * 1.22


def test_markup_default_30():
    assert MARKUP == 0.30


def test_vat_10():
    p = calculate_sell_price(100.0, vat_rate=0.10)
    assert p.net_rounded == 130.0
    assert p.gross_price == 143.0          # 130 * 1.10


def test_costo_zero():
    p = calculate_sell_price(0.0)
    assert p.gross_price == 0.0


def test_costo_negativo_rbuttato():
    try:
        calculate_sell_price(-5.0)
        assert False, "atteso ValueError per costo negativo"
    except ValueError:
        pass


def test_vat_fuori_range_rbuttata():
    try:
        calculate_sell_price(100.0, vat_rate=1.5)
        assert False, "atteso ValueError per vat >= 1"
    except ValueError:
        pass


def test_gross_helper_decimals():
    p = calculate_sell_price(300.0, vat_rate=DEFAULT_VAT_RATE)
    assert p.gross() == 475.8
    assert p.gross(decimals=0) == 476.0    # arrotondamento standard del helper


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"ok: {fn.__name__}")
    print(f"\nTutti i test superati ({len(tests)}.).")
