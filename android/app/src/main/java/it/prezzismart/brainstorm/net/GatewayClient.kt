package it.prezzismart.brainstorm.net

import android.util.Base64
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import org.json.JSONArray
import java.util.concurrent.TimeUnit
import it.prezzismart.brainstorm.model.ProductCard

sealed class GatewayEvent {
    data class Connected(val fillersCached: Int) : GatewayEvent()
    data class ProviderInfo(val id: String, val label: String, val configured: Boolean)
    /** Lista provider inviata dal gateway in session.ready (picker dinamico). */
    data class ProvidersList(val providers: List<ProviderInfo>) : GatewayEvent()
    data object Disconnected : GatewayEvent()
    data class StateChanged(val state: String) : GatewayEvent()
    data class UserTranscript(val text: String) : GatewayEvent()
    data class AssistantDelta(val text: String) : GatewayEvent()
    data class AssistantDone(val text: String) : GatewayEvent()
    data class AudioChunk(
        val kind: String,
        val text: String,
        val sampleRate: Int,
        val pcm: ByteArray
    ) : GatewayEvent()
    data class NoteSaved(val filename: String, val title: String) : GatewayEvent()
    data class WriteProposal(
        val token: String,
        val action: String,
        val target: String,
        val title: String,
        val content: String,
        val newFile: Boolean,
    ) : GatewayEvent()
    data class WriteSaved(val action: String, val target: String, val title: String, val path: String, val created: Boolean) : GatewayEvent()
    data class SearchStatus(val status: String, val message: String? = null) : GatewayEvent()
    data class SearchResults(val query: String = "", val total: Int = 0, val cards: List<ProductCard>) : GatewayEvent()
    data class ProductUpdated(val card: ProductCard) : GatewayEvent()
    data class CoachState(val coachMode: Boolean) : GatewayEvent()
    data class CoachWelcome(val text: String) : GatewayEvent()
    data class Error(val message: String) : GatewayEvent()
}

class GatewayClient(
    private val onEvent: (GatewayEvent) -> Unit
) {
    private val http = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .build()

    @Volatile
    private var socket: WebSocket? = null

    fun connect(url: String) {
        disconnect()
        val req = Request.Builder().url(url).build()
        socket = http.newWebSocket(req, object : WebSocketListener() {
            // GUARDIA STALE: oldSocket.close() e' asincrono, quindi onClosed/
            // onFailure di un socket vecchio possono arrivare DOPO che il nuovo
            // e' gia' connesso: senza il controllo mandavano l'app in
            // DISCONNECTED su una sessione viva (finding #5.1, caso 02/12 07:49).
            override fun onMessage(webSocket: WebSocket, text: String) {
                if (webSocket !== socket) return
                parseMessage(text)
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                if (webSocket !== socket) return
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (webSocket !== socket) return
                onEvent(GatewayEvent.Disconnected)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (webSocket !== socket) return
                onEvent(GatewayEvent.Error(t.message ?: "Connessione WebSocket fallita"))
                onEvent(GatewayEvent.Disconnected)
            }
        })
    }

    fun disconnect() {
        socket?.close(1000, "client_close")
        socket = null
    }

    fun sendConfig(provider: String, voice: String, fillersEnabled: Boolean): Boolean {
        return sendJson(
            JSONObject()
                .put("type", "session.config")
                .put("provider", provider)
                .put("voice", voice)
                .put("fillers_enabled", fillersEnabled)
                .put("sample_rate", 16000)
        )
    }

    fun sendTurnStart() {
        sendJson(JSONObject().put("type", "turn.start"))
    }

    fun sendAudioChunk(pcm: ByteArray) {
        socket?.send(pcm.toByteString(0, pcm.size))
    }

    fun sendTurnCommit() {
        sendJson(JSONObject().put("type", "turn.commit"))
    }

    fun sendTurnCancel() {
        sendJson(JSONObject().put("type", "turn.cancel"))
    }

    /** Scarta SOLO il buffer audio sul gateway (utteranza troppo breve), senza
     *  cancellare il turno attivo o accodato: un colpo di tosse non deve piu'
     *  uccidere una risposta in elaborazione (finding #15.2). */
    fun sendTurnAbortBuffer() {
        sendJson(JSONObject().put("type", "turn.abort_buffer"))
    }

    fun sendSaveNote(instruction: String = "", speak: Boolean = false) {
        sendJson(
            JSONObject()
                .put("type", "note.save")
                .put("instruction", instruction)
                .put("speak", speak)
        )
    }

    fun confirmWrite(token: String) {
        sendJson(JSONObject().put("type", "write.confirm").put("token", token))
    }

    fun denyWrite(token: String) {
        sendJson(JSONObject().put("type", "write.deny").put("token", token))
    }

    fun sendSessionReset() {
        sendJson(JSONObject().put("type", "session.reset"))
    }

    /** Attiva/disattiva la Modalità Coach (turno vocale con prompt coach).
     *  on=true/false forza lo stato (set idempotente), on=null commuta. */
    fun sendCoachToggle(on: Boolean? = null) {
        val obj = JSONObject().put("type", "coach.toggle")
        if (on != null) obj.put("on", on)
        sendJson(obj)
    }

    fun sendSearchStart(query: String, limit: Int = 3, suppliers: String = "all") {
        sendJson(
            JSONObject()
                .put("type", "search.start")
                .put("query", query)
                .put("limit", limit)
                .put("suppliers", suppliers)
        )
    }

    /** Passo 9: ricerca vocale. Invia l'audio come chunk binari (raw PCM 16k)
     *  tra search.voice.start e search.voice.commit. Il gateway trascrive, estrae
     *  i filtri con un LLM e restituisce search.results come una ricerca normale. */
    fun sendSearchVoiceStart() {
        sendJson(JSONObject().put("type", "search.voice.start"))
    }

    fun sendSearchVoiceCommit() {
        sendJson(JSONObject().put("type", "search.voice.commit"))
    }

    private fun sendJson(obj: JSONObject): Boolean {
        val ws = socket ?: run {
            android.util.Log.w("GatewayClient", "send su socket assente: ${obj.optString("type")}")
            return false
        }
        val ok = ws.send(obj.toString())
        if (!ok) {
            // Socket chiuso/coda piena: il messaggio e' PERSO (es. coach.toggle
            // muto = UI dice Coach ON e il gateway risponde normale, finding #5.5).
            android.util.Log.w("GatewayClient", "ws.send rifiutato: ${obj.optString("type")}")
        }
        return ok
    }

    private fun parseMessage(raw: String) {
        val obj = try {
            JSONObject(raw)
        } catch (_: Exception) {
            return
        }

        when (obj.optString("type")) {
            "session.ready" -> {
                onEvent(GatewayEvent.Connected(obj.optInt("fillers_cached", 0)))
                // Picker dinamico: il gateway dichiara i provider disponibili.
                // Lista vuota/assente -> l'app resta sul picker locale di fallback.
                val arr = obj.optJSONArray("providers")
                if (arr != null && arr.length() > 0) {
                    val list = (0 until arr.length()).map { i ->
                        val p = arr.optJSONObject(i) ?: JSONObject()
                        GatewayEvent.ProviderInfo(
                            id = p.optString("id", ""),
                            label = p.optString("label", ""),
                            configured = p.optBoolean("configured", false)
                        )
                    }.filter { it.id.isNotBlank() }
                    if (list.isNotEmpty()) {
                        onEvent(GatewayEvent.ProvidersList(list))
                    }
                }
            }
            "state" -> {
                onEvent(GatewayEvent.StateChanged(obj.optString("state", "idle")))
            }
            "transcript.user" -> {
                onEvent(GatewayEvent.UserTranscript(obj.optString("text", "")))
            }
            "transcript.assistant.delta" -> {
                onEvent(GatewayEvent.AssistantDelta(obj.optString("text", "")))
            }
            "transcript.assistant.done" -> {
                onEvent(GatewayEvent.AssistantDone(obj.optString("text", "")))
            }
            "audio.chunk" -> {
                val b64 = obj.optString("pcm_base64", "")
                if (b64.isNotEmpty()) {
                    val pcm = Base64.decode(b64, Base64.DEFAULT)
                    onEvent(
                        GatewayEvent.AudioChunk(
                            kind = obj.optString("kind", "response"),
                            text = obj.optString("text", ""),
                            sampleRate = obj.optInt("sample_rate", 24000),
                            pcm = pcm
                        )
                    )
                }
            }
            "note.saved" -> {
                onEvent(
                    GatewayEvent.NoteSaved(
                        filename = obj.optString("filename", ""),
                        title = obj.optString("title", "Nota")
                    )
                )
            }
            "write.proposal" -> {
                onEvent(
                    GatewayEvent.WriteProposal(
                        token = obj.optString("token", ""),
                        action = obj.optString("action", ""),
                        target = obj.optString("target", ""),
                        title = obj.optString("title", ""),
                        content = obj.optString("content", ""),
                        newFile = obj.optBoolean("new", false)
                    )
                )
            }
            "write.saved" -> {
                onEvent(
                    GatewayEvent.WriteSaved(
                        action = obj.optString("action", ""),
                        target = obj.optString("target", ""),
                        title = obj.optString("title", ""),
                        path = obj.optString("path", ""),
                        created = obj.optBoolean("created", false)
                    )
                )
            }
            "search.status" -> {
                onEvent(
                    GatewayEvent.SearchStatus(
                        status = obj.optString("status", ""),
                        message = if (obj.has("message")) obj.optString("message", "") else null
                    )
                )
            }
            "search.results" -> {
                val arr = obj.optJSONArray("cards") ?: JSONArray()
                val cards = (0 until arr.length()).map {
                    ProductCard.fromJson(arr.getJSONObject(it))
                }
                onEvent(
                    GatewayEvent.SearchResults(
                        query = obj.optString("query", ""),
                        total = obj.optInt("total", cards.size),
                        cards = cards
                    )
                )
            }
            "product.update" -> {
                if (obj.has("card")) {
                    onEvent(GatewayEvent.ProductUpdated(ProductCard.fromJson(obj.getJSONObject("card"))))
                }
            }
            "coach.state" -> {
                onEvent(GatewayEvent.CoachState(obj.optBoolean("coach_mode", false)))
            }
            "coach.welcome" -> {
                onEvent(GatewayEvent.CoachWelcome(obj.optString("text", "")))
            }
            "error" -> {
                onEvent(GatewayEvent.Error(obj.optString("message", "Errore sconosciuto")))
            }
        }
    }
}
