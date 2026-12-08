package it.prezzismart.brainstorm.ui

import android.os.Handler
import android.os.Looper
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import it.prezzismart.brainstorm.net.GatewayClient
import it.prezzismart.brainstorm.net.GatewayEvent
import it.prezzismart.brainstorm.model.ProductCard

/**
 * Controller della Modalità Cliente: tiene le schede prodotto aggregate e
 * reagisce agli eventi del gateway.
 *
 * - `SearchResults`: sostituisce le schede (risposta veloce della ricerca).
 * - `ProductUpdated`: aggiorna in posto la scheda per id (arricchimento background).
 *
 * Non parla direttamente al client: il controller principale delega gli eventi
 * tramite [dispatch], così resta testabile e isolato dall'audio/turno.
 */
class ProductCardController {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var client: GatewayClient? = null

    var query by mutableStateOf("")
        private set
    var total by mutableStateOf(0)
        private set
    var statusMessage by mutableStateOf<String?>(null)
        private set

    /** true quando il mic della ricerca vocale è aperto (l'utente sta parlanto). */
    var voiceSearching by mutableStateOf(false)
        private set

    /** Schede aggregate in ordine di prezzo (crescente, come inviate dal gateway). */
    val cards = mutableStateListOf<ProductCard>()

    /** Collega il client gateway (chiamato una volta dal controller principale). */
    fun attach(client: GatewayClient) {
        this.client = client
    }

    /** Avvia una ricerca (dalla UI o dalla voce). */
    fun startSearch(query: String, limit: Int = 3, suppliers: String = "all") {
        val q = query.trim()
        if (q.isEmpty()) return
        this.query = q
        this.total = 0
        this.statusMessage = "In ricerca…"
        client?.sendSearchStart(q, limit, suppliers)
    }

    /** Aggiorna lo stato del pulsante mic (ascolto vocale). */
    fun setVoiceSearchActive(searching: Boolean) {
        voiceSearching = searching
    }

    // ------------------------------------------------------ eventi delegati

    fun dispatch(event: GatewayEvent) {
        when (event) {
            is GatewayEvent.SearchResults -> onSearchResults(event.cards, event.query, event.total)
            is GatewayEvent.ProductUpdated -> onProductUpdated(event.card)
            is GatewayEvent.SearchStatus -> {
                statusMessage = when (event.status) {
                    "searching" -> "In ricerca…"
                    "done" -> null
                    "error" -> "Ricerca fallita"
                    else -> event.message
                }
            }
            else -> {}
        }
    }

    private fun onSearchResults(newCards: List<ProductCard>, queryText: String, total: Int) {
        this.query = queryText
        this.total = total
        mainHandler.post {
            cards.clear()
            cards.addAll(newCards)
            statusMessage = null
        }
    }

    private fun onProductUpdated(card: ProductCard) {
        mainHandler.post {
            val idx = cards.indexOfFirst { it.id == card.id }
            if (idx >= 0) cards[idx] = card else cards.add(card)
        }
    }

    /** Pulisce lo stato (es. al cambio modalità o nuova sessione). */
    fun reset() {
        mainHandler.post {
            cards.clear()
            query = ""
            total = 0
            statusMessage = null
        }
    }
}
