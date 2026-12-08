from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pricing import calculate_sell_price, MARKUP, DEFAULT_VAT_RATE

# ---------------------------------------------------------------------------
# Contrato dati — scheda prodotto (Modalità Cliente)
#
# È il formato condiviso tra gateway e app. I nomi dei campi JSON sono in
# snake_case per coerenza con il resto del protocollo (pcm_base64, sample_rate…).
# I nomi delle property Python/Kotlin sono in camelCase.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProductCard:
    id: str
    name: str
    image_url: str = ""          # URL immagine prodotto
    measures: str = ""           # es. "45 cm"
    capacity: str = ""           # es. "13 settle"
    energy_class: str = ""       # es. "A", "B", "A++"
    net_cost: float = 0.0        # costo fornitore netto
    gross_price: float = 0.0     # prezzo de vendita, IVA inclusa
    url: str = ""                # link al prodotto
    supplier: str = ""           # nome fornitore

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "image_url": self.image_url,
            "measures": self.measures,
            "capacity": self.capacity,
            "energy_class": self.energy_class,
            "net_cost": self.net_cost,
            "gross_price": self.gross_price,
            "url": self.url,
            "supplier": self.supplier,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ProductCard":
        return cls(
            id=str(d.get("id", "")),
            name=str(d.get("name", "")),
            image_url=str(d.get("image_url", "")),
            measures=str(d.get("measures", "")),
            capacity=str(d.get("capacity", "")),
            energy_class=str(d.get("energy_class", "")),
            net_cost=float(d.get("net_cost", 0.0)),
            gross_price=float(d.get("gross_price", 0.0)),
            url=str(d.get("url", "")),
            supplier=str(d.get("supplier", "")),
        )

    @classmethod
    def from_price(
        cls,
        *,
        id: str,
        name: str,
        net_cost: float,
        markup: float = MARKUP,
        vat_rate: float = DEFAULT_VAT_RATE,
        image_url: str = "",
        measures: str = "",
        capacity: str = "",
        energy_class: str = "",
        url: str = "",
        supplier: str = "",
    ) -> "ProductCard":
        """Costruisce una scheda calcolando il prezzo de vendita dal costo netto.

        Riutilizza la regola del passo 1 (pricing.calculate_sell_price).
        """
        breakdown = calculate_sell_price(net_cost, markup=markup, vat_rate=vat_rate)
        return cls(
            id=id,
            name=name,
            image_url=image_url,
            measures=measures,
            capacity=capacity,
            energy_class=energy_class,
            net_cost=breakdown.net_cost,
            gross_price=breakdown.gross_price,
            url=url,
            supplier=supplier,
        )


# Campi esposti negli eventi WS. Usati per validazione/documentazione.
FIELDS: tuple[str, ...] = (
    "id", "name", "image_url", "measures", "capacity",
    "energy_class", "net_cost", "gross_price", "url", "supplier",
)
