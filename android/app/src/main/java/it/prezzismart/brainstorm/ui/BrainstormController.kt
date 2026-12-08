package it.prezzismart.brainstorm.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Handler
import android.os.Looper
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.ContextCompat
import it.prezzismart.brainstorm.VoiceSessionService
import it.prezzismart.brainstorm.audio.AudioEngine
import it.prezzismart.brainstorm.audio.DebugLog
import it.prezzismart.brainstorm.audio.HandsFreePipeline
import it.prezzismart.brainstorm.audio.VadEngine
import it.prezzismart.brainstorm.net.GatewayClient
import it.prezzismart.brainstorm.net.GatewayEvent
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

enum class VoiceState {
    DISCONNECTED,
    IDLE,
    LISTENING,
    THINKING,
    SPEAKING
}

data class ChatEntry(
    val isUser: Boolean,
    val text: String
)

data class WriteProposalData(
    val token: String,
    val action: String,
    val title: String,
    val content: String,
    val newFile: Boolean
)

class BrainstormController(context: Context) {
    companion object {
        private const val PREFS = "brainstorm_prefs"
        private const val KEY_URL = "gateway_url"
        private const val KEY_PROVIDER = "provider"
        private const val KEY_VOICE = "voice"
        private const val KEY_FILLERS = "fillers_enabled"
        private const val KEY_HANDS_FREE = "hands_free"
        // ESEMPIO: imposta il tuo gateway nelle Impostazioni dell'app
        const val DEFAULT_URL = "ws://192.168.1.100:8795/ws/session"
        /** Voce speciale: risposte SOLO in testo, nessuna sintesi lato gateway. */
        const val VOICE_NONE = "none"
        /** Max attesa della cattura passiva dopo la fine della lettura (poi si butta). */
        private const val PASSIVE_MAX_WAIT_MS = 20_000L
    }

    private val appContext = context.applicationContext
    private val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val audio = AudioEngine(appContext)
    private val client = GatewayClient(::onGatewayEvent)
    private val debugLog = DebugLog(appContext)

    private var vad: VadEngine? = null
    private var pipeline: HandsFreePipeline? = null
    @Volatile
    private var vadInitializing = false
    private val streaming = AtomicBoolean(false)
    /** true mentre la ricerca vocale (Passo 9) sta registrando dal microfono. */
    private val voiceSearchRecording = AtomicBoolean(false)

    /** true quando lo stato del turn rende opportuno il gating anti-eco (barge-in severo). */
    @Volatile
    private var gateByState = false

    @Volatile
    private var pipelineEpoch = AtomicInteger(0)

    var gatewayUrl by mutableStateOf(prefs.getString(KEY_URL, DEFAULT_URL) ?: DEFAULT_URL)
        private set
    var provider by mutableStateOf(prefs.getString(KEY_PROVIDER, "local_4090") ?: "local_4090")
        private set
    /** Provider dichiarati dal gateway in session.ready: alimentano il picker
     *  dinamico (decisione A1 §14.6). Lista vuota = fallback picker locale. */
    var availableProviders by mutableStateOf<List<GatewayEvent.ProviderInfo>>(emptyList())
        private set
    var voice by mutableStateOf(prefs.getString(KEY_VOICE, "nicola") ?: "nicola")
        private set
    var fillersEnabled by mutableStateOf(prefs.getBoolean(KEY_FILLERS, true))
        private set
    var handsFreeEnabled by mutableStateOf(prefs.getBoolean(KEY_HANDS_FREE, false))
        private set
    var handsFreeActive by mutableStateOf(false)
        private set
    private var coachEnabled by mutableStateOf(false)
        private set

    /** Stato coach DESIDERATO dall'UI: rivagliato al gateway dopo ogni riconnessione
     *  (una nuova sessione ws riparte con coach_mode=false). @Volatile perche' letto
     *  anche dal thread del registratore. */
    @Volatile
    private var coachDesired = false

    /** Stato mani libere prima di entrare in Coach, per ripristinarlo all'uscita. */
    private var handsFreeBeforeCoach = false
    private var coachHandsFreeForced = false

    /** Stato del coach letto dall'ultimo coach.state del gateway. */
    fun coachIsOn(): Boolean = coachEnabled

    var voiceState by mutableStateOf(VoiceState.DISCONNECTED)
        private set
    var micLevel by mutableFloatStateOf(0f)
        private set
    var liveAssistantText by mutableStateOf("")
        private set
    var fillerSubtitle by mutableStateOf<String?>(null)
        private set
    var statusMessage by mutableStateOf("Connessione al gateway...")
        private set
    var hasUnsavedTurns by mutableStateOf(false)
        private set
    var showEndSessionDialog by mutableStateOf(false)
    var showSettingsDialog by mutableStateOf(false)
    var writeProposal by mutableStateOf<WriteProposalData?>(null)
    var writeStatus by mutableStateOf<String?>(null)

    val messages = mutableStateListOf<ChatEntry>()

    /** Modalità Cliente: schede prodotto aggregate + ricerca. */
    val productCardController = ProductCardController()

    init {
        // Il controller cliente usa lo stesso client gateway del brainstroming.
        productCardController.attach(client)
    }

    fun connect() {
        statusMessage = "Connessione a $gatewayUrl..."
        client.connect(gatewayUrl)
    }

    // Riconnessione automatica con backoff: prima, dopo un calo di rete l'app
    // restava muta per sempre finche' l'utente non toccava il pulsante (#5.4).
    private var reconnectAttempts = 0
    private var reconnectPending = false
    private var released = false

    private fun scheduleReconnect() {
        if (released || reconnectPending) return
        reconnectPending = true
        val delayMs = (2_000L shl reconnectAttempts.coerceAtMost(4)).coerceAtMost(30_000L)
        mainHandler.postDelayed({
            reconnectPending = false
            if (released) return@postDelayed
            if (voiceState == VoiceState.DISCONNECTED) {
                reconnectAttempts++
                statusMessage = "Riconnessione ($reconnectAttempts)..."
                connect()
            }
        }, delayMs)
    }

    /** Attiva/disattiva la Modalità Coach (toggle lato gateway). */
    fun toggleCoach() {
        coachDesired = !coachDesired
        client.sendCoachToggle(on = coachDesired)
        syncVoiceService()
    }

    /** Forza il coach di vendita su ON (idempotente). Usato all'ingresso della modalità. */
    fun startCoach() {
        coachDesired = true
        client.sendCoachToggle(on = true)
        syncVoiceService()
    }

    /** Forza il coach di vendita su OFF. Usato quando si lascia la modalità. */
    fun stopCoach() {
        coachDesired = false
        client.sendCoachToggle(on = false)
        syncVoiceService()
    }

    /** Coach: le mani libere sono SEMPRE attive (suggerimenti live a ogni frase).
     *  Ricorda lo stato precedente per ripristinarlo con [exitCoachHandsFree]. */
    fun enterCoachHandsFree(hasMicPermission: Boolean, requestMicPermission: () -> Unit) {
        if (!hasMicPermission) {
            requestMicPermission()
            return
        }
        if (!coachHandsFreeForced) {
            handsFreeBeforeCoach = handsFreeEnabled
            coachHandsFreeForced = true
        }
        if (!handsFreeEnabled) handsFreeEnabled = true
        if (!handsFreeActive) startHandsFree()
    }

    /** Ripristina le mani libere com'erano prima del Coach (solo se le aveva
     *  forzate il Coach; se l'utente le aveva già attive lui, restano attive). */
    fun exitCoachHandsFree() {
        if (!coachHandsFreeForced) return
        coachHandsFreeForced = false
        if (!handsFreeBeforeCoach) {
            handsFreeEnabled = false
            stopHandsFree()
        }
    }

    /** Apre il dialog impostazioni (chiamato dal menu sandwich). */
    fun openSettings() {
        showSettingsDialog = true
    }

    fun updateSettings(newUrl: String, newProvider: String, newVoice: String, newFillers: Boolean) {
        val urlChanged = newUrl.trim() != gatewayUrl
        gatewayUrl = newUrl.trim().ifEmpty { DEFAULT_URL }
        provider = newProvider
        voice = newVoice
        fillersEnabled = newFillers

        prefs.edit()
            .putString(KEY_URL, gatewayUrl)
            .putString(KEY_PROVIDER, provider)
            .putString(KEY_VOICE, voice)
            .putBoolean(KEY_FILLERS, fillersEnabled)
            .apply()

        if (urlChanged || voiceState == VoiceState.DISCONNECTED) {
            connect()
        } else {
            // Se il websocket e' mezzo morto la send non parte in silenzio:
            // senza questo controllo l'utente vede "Configurazione aggiornata"
            // mentre voce/provider nuovi non arrivano MAI al gateway.
            val sent = client.sendConfig(provider, voice, fillersEnabled)
            if (sent) {
                statusMessage = "Configurazione aggiornata"
            } else {
                statusMessage = "Riconnessione per applicare la configurazione..."
                connect()
            }
        }
    }

    // ------------------------------------------------------------------ UI

    fun onMainButtonTap(hasMicPermission: Boolean, requestMicPermission: () -> Unit) {
        if (!hasMicPermission) {
            requestMicPermission()
            return
        }

        when (voiceState) {
            VoiceState.DISCONNECTED -> connect()
            VoiceState.IDLE ->
                if (handsFreeEnabled) {
                    if (handsFreeActive) pauseHandsFree() else startHandsFree()
                } else {
                    startListening()
                }
            VoiceState.LISTENING ->
                if (handsFreeEnabled) pauseHandsFree() else commitListening()
            VoiceState.THINKING, VoiceState.SPEAKING -> cancelTurn()
        }
    }

    fun toggleHandsFree(hasMicPermission: Boolean, requestMicPermission: () -> Unit) {
        if (!hasMicPermission) {
            requestMicPermission()
            return
        }
        handsFreeEnabled = !handsFreeEnabled
        prefs.edit().putBoolean(KEY_HANDS_FREE, handsFreeEnabled).apply()
        if (handsFreeEnabled) {
            startHandsFree()
        } else {
            stopHandsFree()
            statusMessage = "Mani libere disattivate — tocca per parlare"
        }
    }

    // ---------------------------------------------- passo 9: ricerca vocale

    /** Attiva/disattiva la registrazione per la ricerca vocale del Cliente. */
    fun toggleVoiceSearch(hasMicPermission: Boolean, requestMicPermission: () -> Unit) {
        if (!hasMicPermission) {
            requestMicPermission()
            return
        }
        if (voiceSearchRecording.get()) {
            stopVoiceSearch()
        } else {
            startVoiceSearch()
        }
    }

    private fun startVoiceSearch() {
        if (voiceSearchRecording.get()) return
        // Non sovrapporre a un turno vocale in corso.
        if (streaming.get()) cancelTurn()
        // Mani libere attive: il registratore e' gia' partito col callback VAD,
        // startRecording() tornerebbe true SENZA ricollegare l'audio alla
        // ricerca (trovava recording=true). Pausa prima (#16.1).
        if (handsFreeActive) pauseHandsFree()
        voiceSearchRecording.set(true)
        audio.stopPlayback()
        productCardController.setVoiceSearchActive(true)
        client.sendSearchVoiceStart()
        val ok = audio.startRecording(
            onChunk = { pcm -> client.sendAudioChunk(pcm) },
            onLevel = { lvl -> mainHandler.post { micLevel = lvl } }
        )
        if (ok) {
            statusMessage = "Parla pure, sto cercando…"
        } else {
            voiceSearchRecording.set(false)
            productCardController.setVoiceSearchActive(false)
            // Mai sendSearchVoiceCommit() qui: micro morto = buffer vuoto =
            // "Non ho sentito nulla" spurio (finding #16.2).
            statusMessage = "Impossibile avviare il microfono"
        }
    }

    private fun stopVoiceSearch() {
        if (!voiceSearchRecording.get()) return
        voiceSearchRecording.set(false)
        audio.stopRecording()
        productCardController.setVoiceSearchActive(false)
        client.sendSearchVoiceCommit()
        statusMessage = "Cercando…"
    }

    // ------------------------------------------------------- tap-to-talk

    private fun startListening() {
        audio.stopPlayback()
        liveAssistantText = ""
        fillerSubtitle = null
        val ok = audio.startRecording(
            onChunk = { pcm -> client.sendAudioChunk(pcm) },
            onLevel = { lvl -> mainHandler.post { micLevel = lvl } }
        )
        if (ok) {
            // REGISTRAZIONE PRIMA del turn.start: col vecchio ordine, se il mic
            // falliva il gateway rispondeva "listening" e il pulsante restava
            // rosso/INVIA senza alcun audio (finding #16.2).
            client.sendTurnStart()
            gateByState = false
            voiceState = VoiceState.LISTENING
            statusMessage = "Ti ascolto... tocca di nuovo per inviare"
        } else {
            statusMessage = "Impossibile avviare il microfono"
        }
    }

    private fun commitListening() {
        audio.stopRecording()
        gateByState = true
        voiceState = VoiceState.THINKING
        statusMessage = "Elaboro..."
        client.sendTurnCommit()
    }

    private fun cancelTurn() {
        if (handsFreeEnabled) {
            // Mani libere: micro sempre aperto, si interrompe solo il turno in corso.
            streaming.set(false)
            pipelineEpoch.incrementAndGet()
            pipeline?.restart()
        } else {
            audio.stopRecording()
            streaming.set(false)
        }
        // In Tap-to-Talk il gateway doveva continuare a generare e rispedire i
        // chunk dopo lo STOP: la voce ripartiva da sola (finding #15.1).
        client.sendTurnCancel()
        dropPassiveCapture()
        audio.stopPlayback()
        liveAssistantText = ""
        fillerSubtitle = null
        gateByState = false
        voiceState = VoiceState.IDLE
        statusMessage = if (handsFreeEnabled) "Interrotto — parla pure" else "Interrotto — tocca per parlare"
    }

    // --------------------------------------------------------- mani libere

    fun startHandsFree() {
        if (handsFreeActive || voiceState == VoiceState.DISCONNECTED || vadInitializing) return
        // restore da allowBackup o toggle possono chiamare senza permesso RECORD_AUDIO:
        // AudioRecord partiva muto e ogni tap restava senza risposta (finding #5.3).
        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            statusMessage = "Mani libere: mancante permesso microfono"
            return
        }
        // Il modello ONNX si carica una sola volta (~200 ms): fuori dal main thread.
        vadInitializing = true
        Thread({
            try {
                val engine = vad ?: VadEngine(appContext).also { vad = it }
                if (pipeline == null) {
                    pipeline = HandsFreePipeline(
                        vad = engine,
                        onUtteranceStart = ::onPipelineUtteranceStart,
                        onAudio = ::onPipelineAudio,
                        onUtteranceEnd = ::onPipelineUtteranceEnd,
                        log = debugLog::log
                    )
                }
                mainHandler.post {
                    vadInitializing = false
                    if (!handsFreeActive && handsFreeEnabled) startHandsFreeRecording()
                }
            } catch (t: Throwable) {
                mainHandler.post {
                    vadInitializing = false
                    statusMessage = "VAD non disponibile: ${t.message}"
                }
            }
        }, "BrainstormVadInit").start()
    }

    private fun startHandsFreeRecording() {
        audio.stopPlayback()
        liveAssistantText = ""
        fillerSubtitle = null
        pipeline?.restart()
        val ok = audio.startRecording(
            onChunk = { pcm ->
                val p = pipeline
                if (p != null) {
                    val playing = audio.isPlaying()
                    p.gated = gateByState || playing
                    p.speaking = playing
                    // Mentre il TTS PARLA il barge-in vocale è disabilitato SEMPRE
                    // (non solo Coach): sul canale media l'AEC non ha il riferimento
                    // e l'app sentirebbe la propria voce, auto-fermandosi a metà
                    // lettura. L'interruzione durante la lettura si fa col STOP;
                    // durante il THINKING (nessun eco possibile) la voce interrompe
                    // ancora.
                    p.bargeInEnabled = !playing
                    p.process(pcm)
                }
            },
            onLevel = { lvl -> mainHandler.post { micLevel = lvl } }
        )
        if (ok) {
            handsFreeActive = true
            gateByState = false
            voiceState = VoiceState.IDLE
            statusMessage = "Mani libere attive — parla quando vuoi"
            syncVoiceService()
        } else {
            statusMessage = "Impossibile avviare il microfono"
        }
    }

    private fun pauseHandsFree() {
        if (streaming.getAndSet(false)) client.sendTurnCancel()
        pipelineEpoch.incrementAndGet()
        audio.stopRecording()
        handsFreeActive = false
        gateByState = false
        if (voiceState == VoiceState.LISTENING) voiceState = VoiceState.IDLE
        statusMessage = "Mani libere in pausa — tocca per riattivare"
    }

    private fun stopHandsFree() {
        if (streaming.getAndSet(false)) client.sendTurnCancel()
        dropPassiveCapture()
        pipelineEpoch.incrementAndGet()
        audio.stopRecording()
        handsFreeActive = false
        gateByState = false
        pipeline?.restart()
        if (voiceState == VoiceState.LISTENING) voiceState = VoiceState.IDLE
        syncVoiceService()
    }

    // Callback della pipeline: esegue sul thread del registratore.

    // --- Captura PASSIVA: l'utente parla mentre il TTS legge (barge-in inibito). ---
    // Il suo audio viene accumulato e consegnato come turno NON appena la lettura e'
    // finita, cosi' "parlo e non mi ascolta subito" non succede piu'. Le catture
    // che erano solo eco della propria voce le scarta il gateway (eco-testuale).
    private val passiveLock = Any()
    private var passiveBuffer = java.io.ByteArrayOutputStream()
    @Volatile
    private var passiveStreaming = false
    @Volatile
    private var passivePending = false
    /** Instante in cui la cattura passiva e' diventata consegnabile (per il cap). */
    @Volatile
    private var passiveSinceMs = 0L

    private val passiveFlush = object : Runnable {
        override fun run() {
            if (!passivePending) return
            // NON consegnare finche' il turno e' vivo: tra una frase TTS e l'altra
            // la coda di riproduzione resta vuota per secondi (sintesi Qwen 3-6 s)
            // e "audio.isPlaying()" da' falso IN MEZZO alla risposta. Consegnare a
            // meta' turno significava turn.start -> il gateway annullava il turno
            // attivo -> il resto della risposta non e' mai stato pronunciato.
            // Si consegna solo a turno chiuso (state idle) e audio finito.
            val turnAlive = streaming.get() ||
                voiceState == VoiceState.THINKING ||
                voiceState == VoiceState.SPEAKING ||
                audio.isPlaying()
            if (turnAlive) {
                // Oltre il cap si butta la cattura: meglio perdere una frase che
                // azzerare la risposta in corso.
                if (android.os.SystemClock.uptimeMillis() - passiveSinceMs > PASSIVE_MAX_WAIT_MS) {
                    dropPassiveCapture()
                    return
                }
                mainHandler.postDelayed(this, 250)
                return
            }
            passivePending = false
            val data = synchronized(passiveLock) {
                val b = passiveBuffer.toByteArray()
                passiveBuffer = java.io.ByteArrayOutputStream()
                b
            }
            // ~500 ms di audio minimo (16 kHz mono 16 bit = 32000 B/s): sotto, spazzatura.
            if (data.size < 16000) return
            client.sendTurnStart()
            client.sendAudioChunk(data)
            client.sendTurnCommit()
            gateByState = true
            voiceState = VoiceState.THINKING
            statusMessage = "Elaboro..."
        }
    }

    /** Scarta la captura passiva non consegnata (cambio stato/uscita). */
    private fun dropPassiveCapture() {
        passivePending = false
        passiveStreaming = false
        synchronized(passiveLock) { passiveBuffer = java.io.ByteArrayOutputStream() }
    }

    private fun onPipelineUtteranceStart(preroll: ByteArray, gated: Boolean, passive: Boolean) {
        val epoch = pipelineEpoch.get()
        if (passive) {
            synchronized(passiveLock) {
                passiveBuffer = java.io.ByteArrayOutputStream()
                passiveBuffer.write(preroll)
            }
            passiveStreaming = true
            // Niente messaggio di stato: l'eco della propria voce innesca la
            // captura passiva a QUASI ogni turno; il messaggio sarebbe rumore.
            // Se la cattura era voce vera, il messaggio "Elaboro..." arriva al flush.
            return
        }
        if (gated) {
            // BARGE-IN (solo durante il THINKING, dove l'eco e' impossibile):
            // NON manda piu' turn.cancel. Un nuovo parlato (o una voce di fondo
            // in mani libere) azzerava la risposta in elaborazione prima che
            // venisse pronunciata: con voci continue nessun turno arrivava in
            // fondo e "la voce non risponde piu'" (log 25/11). Il gateway ora
            // accoda questa utteranza e completa entrambe.
            mainHandler.post {
                audio.stopPlayback()
                liveAssistantText = ""
                fillerSubtitle = null
            }
        }
        dropPassiveCapture()
        client.sendTurnStart()
        client.sendAudioChunk(preroll)
        streaming.set(true)
        gateByState = false
        mainHandler.post {
            if (pipelineEpoch.get() == epoch) {
                voiceState = VoiceState.LISTENING
                statusMessage = if (gated) "Ti ho sentito — ti ascolto" else "Ti ascolto..."
            }
        }
    }

    private fun onPipelineAudio(chunk: ByteArray) {
        if (passiveStreaming) {
            synchronized(passiveLock) { passiveBuffer.write(chunk) }
            return
        }
        if (streaming.get()) client.sendAudioChunk(chunk)
    }

    private fun onPipelineUtteranceEnd(durationMs: Long, passive: Boolean) {
        if (passive) {
            passiveStreaming = false
            if (durationMs >= HandsFreePipeline.MIN_UTTERANCE_MS) {
                passivePending = true
                passiveSinceMs = android.os.SystemClock.uptimeMillis()
                mainHandler.postDelayed(passiveFlush, 60)
            } else {
                dropPassiveCapture()
            }
            return
        }
        if (!streaming.getAndSet(false)) return
        if (durationMs < HandsFreePipeline.MIN_UTTERANCE_MS) {
            // troppo corto: probabile colpo di tosse. NON turn.cancel (che sul
            // gateway ammazza anche active_turn_task e coda riaprendo il
            // livelock di fa823e3): si butta SOLO il buffer audio (#15.2).
            client.sendTurnAbortBuffer()
            gateByState = false
            mainHandler.post {
                if (voiceState == VoiceState.LISTENING) {
                    voiceState = VoiceState.IDLE
                    statusMessage = "Mani libere attive — parla pure"
                }
            }
        } else {
            gateByState = true
            mainHandler.post {
                voiceState = VoiceState.THINKING
                statusMessage = "Elaboro..."
            }
            client.sendTurnCommit()
        }
    }

    // ------------------------------------------------------------ sessione

    fun requestSaveNote() {
        if (messages.isEmpty()) {
            statusMessage = "Nessuno scambio da salvare"
            return
        }
        statusMessage = "Salvataggio nota in corso..."
        client.sendSaveNote(speak = false)
    }

    fun confirmWriteProposal() {
        val proposal = writeProposal ?: return
        writeProposal = null
        writeStatus = null
        statusMessage = "Salvataggio in corso..."
        client.confirmWrite(proposal.token)
    }

    fun denyWriteProposal() {
        val proposal = writeProposal ?: return
        writeProposal = null
        writeStatus = null
        statusMessage = "Non ho salvato nulla"
        client.denyWrite(proposal.token)
    }

    fun requestEndSession() {
        if (hasUnsavedTurns && messages.isNotEmpty()) {
            showEndSessionDialog = true
        } else {
            resetSession()
        }
    }

    private var pendingEndSessionAfterSave = false

    fun saveAndResetSession() {
        showEndSessionDialog = false
        statusMessage = "Salvataggio nota e chiusura..."
        pendingEndSessionAfterSave = true
        client.sendSaveNote(speak = false)
        // Il reset NON deve arrivare PRIMA del salvataggio: col vecchio 1200 ms
        // fissi, un gateway lento perdeva il transcript (session.reset azzerava
        // i messaggi mentre note.save era in volo). Si aspetta note.saved;
        // questo e' solo il fallback di sicurezza se non arriva (#18.2).
        mainHandler.postDelayed({
            if (pendingEndSessionAfterSave) {
                pendingEndSessionAfterSave = false
                resetSession()
            }
        }, 10_000)
    }

    fun resetSession() {
        showEndSessionDialog = false
        streaming.set(false)
        pipelineEpoch.incrementAndGet()
        audio.stopPlayback()
        dropPassiveCapture()
        if (handsFreeEnabled) {
            pipeline?.restart()
        } else {
            audio.stopRecording()
        }
        client.sendSessionReset()
        messages.clear()
        liveAssistantText = ""
        fillerSubtitle = null
        hasUnsavedTurns = false
        gateByState = false
        // Il gateway azzera coach_mode: anche l'app deve sincronizzarsi, o la UI
        // resta in Coach mentre il backend risponde come brainstorming (#18.3).
        coachEnabled = false
        coachDesired = false
        if (voiceState != VoiceState.DISCONNECTED) {
            voiceState = VoiceState.IDLE
        }
        syncVoiceService()
        statusMessage = if (handsFreeEnabled && handsFreeActive) {
            "Nuova sessione — mani libere attive"
        } else {
            "Nuova sessione pronta"
        }
    }

    fun release() {
        released = true
        runCatching { appContext.stopService(Intent(appContext, VoiceSessionService::class.java)) }
        audio.release()
        client.disconnect()
        pipeline = null
        vad?.close()
        vad = null
        debugLog.release()
    }

    /**
     * Tiene in vita la sessione quando lo schermo si spegne/locka a mano:
     * foreground service di tipo microphone + wake lock (vedi [VoiceSessionService]).
     * Serve perche' il TTS ora e' sul canale media e il microfono in background,
     * senza servizio in primo piano, viene congelato da Android.
     */
    private fun syncVoiceService() {
        val wanted = coachDesired ||
            (handsFreeEnabled && voiceState != VoiceState.DISCONNECTED)
        val intent = Intent(appContext, VoiceSessionService::class.java)
        runCatching {
            if (wanted) {
                ContextCompat.startForegroundService(appContext, intent)
            } else {
                appContext.stopService(intent)
            }
        }
    }

    // ------------------------------------------------------------- gateway

    private fun onGatewayEvent(event: GatewayEvent) {
        mainHandler.post {
            when (event) {
                is GatewayEvent.Connected -> {
                    voiceState = VoiceState.IDLE
                    client.sendConfig(provider, voice, fillersEnabled)
                    // Nuova sessione ws = nuovo SessionState lato gateway (coach_mode=false):
                    // se l'UI è in Modalità Coach, riattivalo, altrimenti il turno
                    // risponderebbe come brainstorming.
                    if (coachDesired) client.sendCoachToggle(on = true)
                    statusMessage = "Pronto • 4090 / VoiceBox (${event.fillersCached} filler pronti)"
                    reconnectAttempts = 0
                    if (handsFreeEnabled && !handsFreeActive) {
                        // allowBackup puo' ripristinare hands_free=true SENZA il
                        // permesso RECORD_AUDIO dopo una reinstallazione: partire
                        // senza microfono = zero turni senza spiegazioni (#5.3).
                        if (ContextCompat.checkSelfPermission(appContext, Manifest.permission.RECORD_AUDIO)
                            == PackageManager.PERMISSION_GRANTED
                        ) {
                            startHandsFree()
                        } else {
                            statusMessage = "Mani libere: mancanti permessi microfono"
                        }
                    }
                    syncVoiceService()
                }
                is GatewayEvent.ProvidersList -> {
                    // Picker dinamico: il gateway ha dichiarato i provider disponibili.
                    availableProviders = event.providers
                }
                is GatewayEvent.Disconnected -> {
                    // Ferma SEMPRE il microfono: con mani libere attiva il thread
                    // audio/restava orfano e al riconnettere si sommaro' un secondo
                    // registratore (finding #5.2).
                    audio.stopRecording()
                    dropPassiveCapture()
                    streaming.set(false)
                    handsFreeActive = false
                    gateByState = false
                    voiceState = VoiceState.DISCONNECTED
                    statusMessage = "Disconnesso — riconnessione automatica..."
                    scheduleReconnect()
                    syncVoiceService()
                }
                is GatewayEvent.StateChanged -> {
                    voiceState = when (event.state) {
                        "listening" -> VoiceState.LISTENING
                        "thinking" -> VoiceState.THINKING
                        "speaking" -> VoiceState.SPEAKING
                        else -> VoiceState.IDLE
                    }
                    gateByState = voiceState == VoiceState.THINKING || voiceState == VoiceState.SPEAKING
                    if (voiceState == VoiceState.IDLE) {
                        fillerSubtitle = null
                        statusMessage = if (handsFreeEnabled && handsFreeActive) {
                            "Mani libere attive — parla pure"
                        } else {
                            "Pronto — tocca per parlare"
                        }
                    }
                }
                is GatewayEvent.UserTranscript -> {
                    if (event.text.isNotBlank()) {
                        messages.add(ChatEntry(isUser = true, text = event.text))
                        hasUnsavedTurns = true
                    }
                }
                is GatewayEvent.AssistantDelta -> {
                    fillerSubtitle = null
                    liveAssistantText += event.text
                }
                is GatewayEvent.AssistantDone -> {
                    liveAssistantText = ""
                    fillerSubtitle = null
                    if (event.text.isNotBlank()) {
                        messages.add(ChatEntry(isUser = false, text = event.text))
                        hasUnsavedTurns = true
                    }
                }
                is GatewayEvent.AudioChunk -> {
                    when (event.kind) {
                        "filler" -> {
                            fillerSubtitle = event.text
                            statusMessage = event.text
                            // REGRESSIONE v0.4.4 (fa823e3): l'enqueuePlayback era
                            // rimasto solo nel ramo else e i chunk filler/welcome
                            // venivano BUTTATI: l'app restava muta in attesa.
                            if (!streaming.get()) {
                                audio.enqueuePlayback(event.pcm, event.sampleRate, isFiller = true)
                            }
                        }
                        "welcome" -> {
                            // Benvenuto del coach: riproduzione discreta, nessun status
                            // "sta rispondendo" (non è una risposta alla voce dell'utente).
                            fillerSubtitle = null
                            statusMessage = event.text
                            audio.enqueuePlayback(event.pcm, event.sampleRate)
                        }
                        else -> {
                            fillerSubtitle = null
                            if (!coachEnabled && streaming.get()) {
                                // Mani libere, barge-in in corso: l'utente ha gia'
                                // avviato un nuovo turno e la voce del turno
                                // vecchio non va sovrapposta alla sua. Il gateway
                                // ha accodato il nuovo audio: la risposta arriva
                                // (un po' piu' tardi) per quello.
                                statusMessage = "Ti ascolto..."
                            } else {
                                statusMessage = if (handsFreeEnabled) {
                                    "Sta rispondendo... (parla sopra per interrompere)"
                                } else {
                                    "Sta rispondendo... (tocca per interrompere)"
                                }
                                audio.enqueuePlayback(event.pcm, event.sampleRate, isFiller = event.kind == "filler")
                            }
                        }
                    }
                }
                is GatewayEvent.NoteSaved -> {
                    hasUnsavedTurns = false
                    statusMessage = "Nota salvata: ${event.filename}"
                    if (pendingEndSessionAfterSave) {
                        // "Chiudi sessione" ha aspettato QUESTO evento per il reset.
                        pendingEndSessionAfterSave = false
                        resetSession()
                    }
                }
                is GatewayEvent.WriteProposal -> {
                    writeProposal = WriteProposalData(
                        token = event.token,
                        action = event.action,
                        title = event.title,
                        content = event.content,
                        newFile = event.newFile
                    )
                    writeStatus = if (event.newFile) "Nuovo file — verifica il testo e conferma" else "Verifica il testo e conferma il salvataggio"
                }
                is GatewayEvent.WriteSaved -> {
                    hasUnsavedTurns = false
                    writeProposal = null
                    writeStatus = null
                    val verb = if (event.created) "Creato" else "Aggiornato"
                    statusMessage = "$verb ${event.action}: ${event.title}"
                }
                is GatewayEvent.SearchStatus,
                is GatewayEvent.SearchResults,
                is GatewayEvent.ProductUpdated -> {
                    // Modalità Cliente: gli eventi ricerca vanno alle schede aggregate.
                    productCardController.dispatch(event)
                }
                is GatewayEvent.CoachState -> {
                    coachEnabled = event.coachMode
                }
                is GatewayEvent.CoachWelcome -> {
                    messages.add(ChatEntry(isUser = false, text = event.text))
                    hasUnsavedTurns = true
                }
                is GatewayEvent.Error -> {
                    statusMessage = event.message
                }
            }
        }
    }
}
