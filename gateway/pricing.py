from __future__ import annotations

import math
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Regola di prezzo — Modalità Cliente (decisione prodotto 2026-11-24)
#
#   - ricarico `MARKUP` (30%) sul costo fornitore NETTO;
#   - arrotondamento PER ECCESSO alle decine di euro sul netto così ottenuto;
#   - IVA `vat_rate` aggiunta in posizione successiva -> prezzo IVA inclusa.
#
# Il prezzo lordo risultante MANTIENE i centesimi: l'arrotondamento alle decine
# riguarda SOLO il passo del ricarico. Chi usa il prezzo (UI/LLM) può
# eventualmente arrotondare anche il lordo, ma non è previsto da questa regola.
# ---------------------------------------------------------------------------

MARKUP = 0.30
DEFAULT_VAT_RATE = 0.22  # lavastoviglie / grandi elettrodomestici / elettronica

# Aliene IVA % per macro-categoria (da verificare ed estendere).
VAT_RATES: dict[str, float] = {
    "elettrodomestici": 0.22,
    "elettronica": 0.22,
    "informatica": 0.22,
    "telefono": 0.22,
    "accessori": 0.22,
}


@dataclass(frozen=True)
class PriceBreakdown:
    """Scomposizione completa del prezzo di vendita."""

    net_cost: float          # costo fornitore netto inserito
    net_markup: float        # netto dopo ricarico (net_cost * (1+markup))
    net_rounded: float       # netto arrotondato PER ECCESSO alle decine
    vat_rate: float          # aliquota IVA applicata
    vat_amount: float        # importo IVA
    gross_price: float       # prezzo de vendita, IVA inclusa

    def gross(self, decimals: int = 2) -> float:
        return round(self.gross_price, decimals)


def ceil_to_tens(value: float) -> float:
    """Arrotonda PER ECCESSO alle decine di euro più prossime."""
    return math.ceil(value / 10.0) * 10.0


def calculate_sell_price(
    net_cost: float,
    markup: float = MARKUP,
    vat_rate: float = DEFAULT_VAT_RATE,
) -> PriceBreakdown:
    """Calcola il prezzo de vendita dal costo fornitore netto.

    Solleva ValueError se costo, ricarico o aliquota sono fuori dominio.
    """
    if net_cost < 0:
        raise ValueError("costo netto non negativo")
    if markup < 0:
        raise ValueError("ricarico non negativo")
    if not 0 <= vat_rate < 1:
        raise ValueError("aliquota IVA fuori range [0,1)")

    net_markup = net_cost * (1 + markup)
    net_rounded = ceil_to_tens(net_markup)
    vat_amount = net_rounded * vat_rate
    gross_price = net_rounded * (1 + vat_rate)
    return PriceBreakdown(
        net_cost=net_cost,
        net_markup=round(net_markup, 2),
        net_rounded=net_rounded,
        vat_rate=vat_rate,
        vat_amount=round(vat_amount, 2),
        gross_price=round(gross_price, 2),
    )
