"""Test per search_products (Modalità Cliente, Passo 4).

Usa i DATI REALI raccolti dall'API :8767 per "lavastoviglie 45cm incasso".
Eseguire da gateway_:  .venv/bin/python test_search_products.py
"""

from search_products import transform_items, _normalize_net_price, _build_image_url
from models import ProductCard

# 7 prodotti reali (Alongi x3, EDM x1, Eurocom x3) con prezzi ex-IVA reali.
FIXTURE = [
    {"supplier": "alongi", "title": "HOOVER NEW HI1C5SB1FS | 32901766 | EX HDIH2T1045 | Lavastoviglie a scomparsa totale, 45cm, Classe Energetica C, 8 programmi, Int", "sku": "HI1C5SB1FS", "brand": "HOOVER", "price_excl_vat": 356.32, "price_incl_vat": 434.71, "availability": "In magazzino 1", "url": "https://b2b.alongidistribuzione.it/x", "image_url": ""},
    {"supplier": "alongi", "title": "Electrolux Partner KEAD2221L | Lavastoviglie | integrata totale | 45cm | E | Serie 300 | Nero | 9 coperti", "sku": "KEAD2221L", "brand": "Electrolux", "price_excl_vat": 405.31, "price_incl_vat": 494.48, "availability": "In magazzino 3", "url": "https://b2b.alongidistribuzione.it/y", "image_url": ""},
    {"supplier": "alongi", "title": "Haier BI XI1C3TB2FB 32901570 Lavastoviglie 45 cm", "sku": "XI1C3TB2FB", "brand": "Haier", "price_excl_vat": 426.69, "price_incl_vat": 520.56, "availability": "In magazzino 1", "url": "https://b2b.alongidistribuzione.it/z", "image_url": ""},
    {"supplier": "edm", "title": "DAEWOO DI1E6SW49E", "sku": "DI1E6SW49E", "brand": "DAEWOO", "price_excl_vat": 323.46, "price_incl_vat": 394.62, "availability": "Ordinabile", "description": "DAEWOO DI1E6SW49E | Lavastoviglie a Scomparsa Totale 45 cm, 10 Coperti, 2 Cesti, 6 Programmi, 49 dB, Classe E, Bianco.", "url": "https://b2b.edmelettrodomestici.it/lavastoviglie-da-incasso/7008-daewoo-di1e6sw49e.html", "image_url": "", "id": "7008"},
    {"supplier": "eurocom", "title": "ELECTROLUX LAVAST.EES63400L 45CM INCAS.", "sku": "163676", "brand": "", "price_excl_vat": 467.09, "price_incl_vat": 0, "availability": "", "url": "https://www.eurocomdistribuzione.it/a", "image_url": "/product/image/medium/163676_1.jpg", "id": "163676"},
    {"supplier": "eurocom", "title": "SAMSUNG LAVAST.DW50R4060BB 45cm (E) INCASSO", "sku": "152088", "brand": "", "price_excl_vat": 304.01, "price_incl_vat": 0, "availability": "", "url": "https://www.eurocomdistribuzione.it/b", "image_url": "/product/image/medium/152088_1.jpg", "id": "152088"},
    {"supplier": "eurocom", "title": "BOSCH LAVAST.SMV25EX02E (E)", "sku": "156044", "brand": "", "price_excl_vat": 335.84, "price_incl_vat": 0, "availability": "", "url": "https://www.eurocomdistribuzione.it/c", "image_url": "/product/image/medium/156044_1.jpg", "id": "156044"},
    # prodotto senza prezzo -> deve essere escluso
    {"supplier": "eurocom", "title": "PRODOTTO SENZA PREZZO", "sku": "999", "price_excl_vat": 0, "price_incl_vat": 0, "url": "", "image_url": ""},
]


def test_ordina_per_netto_crescente():
    cards = transform_items(FIXTURE, limit=3)
    assert len(cards) == 3
    netti = [c.net_cost for c in cards]
    # ordinati per prezzo netto crescente: Samsung 304,01 > Daewoo 323,46 > Bosch 335,84
    assert netti == [304.01, 323.46, 335.84]
    assert netti == sorted(netti)
    assert [c.supplier for c in cards] == ["eurocom", "edm", "eurocom"]


def test_prezzo_vendita_calcolato():
    cards = transform_items(FIXTURE, limit=10)
    samsung = next(c for c in cards if "samsung" in c.name.lower())
    # netto 304.01 * 1.30 = 395.21 -> 400 (per eccesso) * 1.22 = 488.0
    assert samsung.net_cost == 304.01
    assert samsung.gross_price == 488.0


def test_esclude_senza_prezzo():
    cards = transform_items(FIXTURE, limit=10)
    assert all(c.net_cost > 0 for c in cards)
    assert not any("SENZA PREZZO" in c.name for c in cards)


def test_estrae_classe_capacita_measure_edm():
    cards = transform_items(FIXTURE, limit=10)
    edm = next(c for c in cards if c.supplier == "edm")
    # descrizione EDM: "...45 cm, 10 Coperti, 2 Cesti, 6 Programmi, 49 dB, Classe E, Bianco."
    assert edm.energy_class == "E"
    assert edm.capacity == "10 coperti"
    assert edm.measures == "45 cm"


def test_estrae_classe_dal_titles_alongi():
    cards = transform_items(FIXTURE, limit=10)
    hoover = next(c for c in cards if "hoover" in c.name.lower())
    # titolo Alongi: "...45cm, Classe Energetica C, 8 programmi..."
    assert hoover.energy_class == "C"
    assert hoover.measures == "45 cm"


def test_image_url_eurocom_relativo_ricostruito():
    cards = transform_items(FIXTURE, limit=10)
    samsung = next(c for c in cards if "samsung" in c.name.lower())
    assert samsung.image_url == "https://www.eurocomdistribuzione.it/product/image/medium/152088_1.jpg"


def test_image_url_alongi_vuota():
    cards = transform_items(FIXTURE, limit=10)
    alongi = [c for c in cards if c.supplier == "alongi"]
    assert all(c.image_url == "" for c in alongi)


def test_normalize_net_price_incluso_scorpa():
    # solo lordo -> scorpora /1.22
    assert _normalize_net_price({"price_excl_vat": 0, "price_incl_vat": 434.71}) == 356.32
    # ex-IVA preferito
    assert _normalize_net_price({"price_excl_vat": 356.32, "price_incl_vat": 434.71}) == 356.32
    # nessun prezzo
    assert _normalize_net_price({"price_excl_vat": 0, "price_incl_vat": 0}) is None


def test_build_image_url_http_rimane():
    assert _build_image_url("alongi", "https://cdn.x/y.jpg") == "https://cdn.x/y.jpg"
    assert _build_image_url("eurocom", "") == ""


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    for fn in tests:
        fn()
        print(f"ok: {fn.__name__}")
    print(f"\nTutti i test superati ({len(tests)}.).")
