package it.prezzismart.brainstorm.model

import org.json.JSONObject

/**
 * Contrato dati — scheda prodotto (Modalità Cliente).
 *
 * Speculare al `ProductCard` Python (gateway/models.py). I campi JSON sono in
 * snake_case (image_url, net_cost, gross_price…); le property Kotlin in camelCase.
 */
data class ProductCard(
    val id: String,
    val name: String,
    val imageUrl: String = "",
    val measures: String = "",      // es. "45 cm"
    val capacity: String = "",      // es. "13 settle"
    val energyClass: String = "",   // es. "A", "B", "A++"
    val netCost: Double = 0.0,
    val grossPrice: Double = 0.0,   // prezzo de vendita, IVA inclusa
    val url: String = "",
    val supplier: String = ""
) {
    fun toJsonObject(): JSONObject = JSONObject().apply {
        put("id", id)
        put("name", name)
        put("image_url", imageUrl)
        put("measures", measures)
        put("capacity", capacity)
        put("energy_class", energyClass)
        put("net_cost", netCost)
        put("gross_price", grossPrice)
        put("url", url)
        put("supplier", supplier)
    }

    companion object {
        fun fromJson(obj: JSONObject): ProductCard = ProductCard(
            id = obj.optString("id", ""),
            name = obj.optString("name", ""),
            imageUrl = obj.optString("image_url", ""),
            measures = obj.optString("measures", ""),
            capacity = obj.optString("capacity", ""),
            energyClass = obj.optString("energy_class", ""),
            netCost = obj.optDouble("net_cost", 0.0),
            grossPrice = obj.optDouble("gross_price", 0.0),
            url = obj.optString("url", ""),
            supplier = obj.optString("supplier", "")
        )
    }
}
