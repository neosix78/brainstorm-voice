package it.prezzismart.brainstorm.audio

import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Macchina a stati sopra il flusso microfonico continuo:
 *
 * - SILENZIO: tiene un anello degli ultimi ~600 ms (pre-roll), cerca l'inizio parola.
 * - IN_UTTERANZA: emette l'audio in streaming; chiude dopo [trailingSilenceMs] di silenzio.
 *
 * Modalita' GATED (mentre il Thinker pensa/parla): soglia e conferma piu' severe per il
 * barge-in, e il pre-roll viene tagliato alla sola coda vocale (meno eco del TTS).
 * I callback avvengono sul thread del registratore: chi riceve deve essere thread-safe
 * (i send WebSocket di OkHttp lo sono; per la UI postare sul main thread).
 */
class HandsFreePipeline(
    private val vad: VadEngine,
    private val onUtteranceStart: (preroll: ByteArray, gated: Boolean, passive: Boolean) -> Unit,
    private val onAudio: (ByteArray) -> Unit,
    private val onUtteranceEnd: (durationMs: Long, passive: Boolean) -> Unit,
    private val log: (String) -> Unit = {}
) {
    companion object {
        private const val FRAME_SAMPLES = VadEngine.WINDOW_SAMPLES
        private const val FRAME_BYTES = FRAME_SAMPLES * 2
        private const val RING_FRAMES = 19          // ~600 ms di pre-roll

        // modalità libera (IDLE/LISTENING)
        private const val START_PROB = 0.50f
        private const val START_CONFIRM_FRAMES = 3  // ~96 ms

        // modalità gated (barge-in durante THINKING/SPEAKING)
        private const val BARGE_PROB = 0.62f
        private const val BARGE_CONFIRM_FRAMES = 13 // ~416 ms di voce continua

        // gated MENTRE LA VOCE STA PARLANDO: il TTS esce dal canale MEDIA e l'AEC
        // non ne ha il riferimento -> a volume alto il micro sente FRASE COMPLETA
        // di TTS (prob. VAD alta). Serve una prova molto piu' forte per non
        // auto-interrompersi; l'interruzione voluta resta possibile parlando
        // vicino al micro ad alta voce.
        private const val SPEAK_BARGE_PROB = 0.90f
        private const val SPEAK_CONFIRM_FRAMES = 19 // ~608 ms di voce continua

        private const val END_PROB = 0.35f
        // 1200 ms: con 700 la frase si chiudeva al primo respiro/pensiero a meta'
        // ("tronca quello che dico" - requisito 25/11). Il costo e' ~0.5 s di latenza
        // in piu' per turno: giusto compromesso per non tagliare le frasi.
        private const val TRAILING_SILENCE_MS = 1200L
        const val MIN_UTTERANCE_MS = 300L

        // Tetto massimo di un'utteranza: col negozio rumoroso (TV, voci) la prob
        // puo' non scendere mai sotto END_PROB e il commit non partirebbe MAI,
        // con buffer gateway in crescita infinita (finding #6).
        private const val MAX_UTTERANCE_MS = 25_000L
    }

    private enum class Phase { SILENT, SPEAKING }

    @Volatile
    var gated = false

    /** true mentre il TTS STA producendo audio: gating anti-eco ancora piu' duro. */
    @Volatile
    var speaking = false

    /** Se false, in modalità gated NON si innesca mai il barge-in.
     *  Usato dal Coach: il suggerimento è corto, va lasciato finire
     *  (eco della cassa e interiezioni lo tagliavano a metà). */
    @Volatile
    var bargeInEnabled = true

    private var phase = Phase.SILENT
    private var passiveMode = false
    private var highRun = 0
    private var lastVoiceNs = 0L
    private var utteranceStartNs = 0L
    private var utteranceVoiceEndNs = 0L
    private var frameIdx = 0L
    private var uttSumProb = 0.0
    private var uttMaxProb = 0f
    private var uttFrames = 0
    private var lastRms = 0f

    private val ring = ArrayDeque<ByteArray>(RING_FRAMES)

    // restart() veniva chiamato dal Main Thread mentre il registratore era dentro
    // process()->vad.probability(): ring.clear() su ArrayDeque non thread-safe e
    // vad.resetState() che close()a un OnnxTensor in uso = crash del thread audio
    // (finding #3). Il reset avviene ORA solo sul thread del registratore.
    @Volatile
    private var restartRequested = false

    private var leftover = ByteArray(0)

    /** Richiama la ricerca dell'inizio utteranza (es. dopo un commit fallito). */
    fun restart() {
        restartRequested = true
        log("RESTART requested")
    }

    private fun applyRestart() {
        restartRequested = false
        phase = Phase.SILENT
        highRun = 0
        ring.clear()
        passiveMode = false
        leftover = ByteArray(0)
        vad.resetState()
        log("RESTART phase=SILENT")
    }

    /** Riceve chunk PCM16 mono 16 kHz multipli di 1024 byte (512 campioni). */
    fun process(chunk: ByteArray, rms: Float = 0f) {
        lastRms = rms
        if (restartRequested) applyRestart()
        // AudioRecord.read() puo' restituire meno di 1024 byte: i residui vanno
        // accumulati, non buttati (finding #2.3).
        val data = if (leftover.isEmpty()) chunk else leftover + chunk
        leftover = ByteArray(0)
        var off = 0
        while (off + FRAME_BYTES <= data.size) {
            processFrame(data, off)
            off += FRAME_BYTES
        }
        if (off < data.size) leftover = data.copyOfRange(off, data.size)
    }

    private fun processFrame(chunk: ByteArray, offset: Int) {
        val frame = chunk.copyOfRange(offset, offset + FRAME_BYTES)
        val shorts = ShortArray(FRAME_SAMPLES)
        ByteBuffer.wrap(frame).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(shorts)
        val prob = vad.probability(shorts)
        val now = System.nanoTime()
        val startProb = if (gated) {
            if (speaking) SPEAK_BARGE_PROB else BARGE_PROB
        } else {
            START_PROB
        }
        val confirmFrames = if (gated) {
            if (speaking) SPEAK_CONFIRM_FRAMES else BARGE_CONFIRM_FRAMES
        } else {
            START_CONFIRM_FRAMES
        }
        frameIdx++

        if (frameIdx % 50L == 0L) {
            log("HB gated=$gated prob=${"%.3f".format(prob)} rms=${"%.3f".format(lastRms)}")
        }

        when (phase) {
            Phase.SILENT -> {
                ring.addLast(frame)
                while (ring.size > RING_FRAMES) ring.removeFirst()

                if (prob >= startProb) {
                    highRun++
                    if (highRun >= confirmFrames) {
                        phase = Phase.SPEAKING
                        // gated ma barge-in inibito (= il TTS sta leggendo): cattura
                        // PASSIVA, l'ascolto avviene senza fermare la lettura. La
                        // decisione cosa farne (inviare dopo o buttar via) e' del
                        // controller; l'eco della propria voce la filtra il gateway.
                        passiveMode = gated && !bargeInEnabled
                        utteranceStartNs = now - confirmFrames * 32_000_000L
                        lastVoiceNs = now
                        utteranceVoiceEndNs = now
                        uttSumProb = 0.0
                        uttMaxProb = 0f
                        uttFrames = 0
                        val frames = if (gated) ring.takeLast(confirmFrames) else ring.toList()
                        ring.clear()
                        val preroll = java.io.ByteArrayOutputStream().apply {
                            frames.forEach { write(it) }
                        }.toByteArray()
                        log("START gated=$gated passive=$passiveMode prerollBytes=${preroll.size}")
                        onUtteranceStart(preroll, gated, passiveMode)
                    }
                } else if (prob < END_PROB) {
                    highRun = 0
                }
            }

            Phase.SPEAKING -> {
                onAudio(frame)
                uttSumProb += prob
                uttMaxProb = maxOf(uttMaxProb, prob)
                uttFrames++
                if (prob >= END_PROB) {
                    lastVoiceNs = now
                    utteranceVoiceEndNs = now
                } else if (now - lastVoiceNs > TRAILING_SILENCE_MS * 1_000_000L ||
                    now - utteranceStartNs > MAX_UTTERANCE_MS * 1_000_000L
                ) {
                    val forced = now - utteranceStartNs > MAX_UTTERANCE_MS * 1_000_000L
                    val durMs = (utteranceVoiceEndNs - utteranceStartNs) / 1_000_000L
                    val avg = if (uttFrames > 0) uttSumProb / uttFrames else 0.0
                    val endedPassive = passiveMode
                    passiveMode = false
                    phase = Phase.SILENT
                    highRun = 0
                    ring.clear()
                    log("END durMs=$durMs frames=$uttFrames passive=$endedPassive forced=$forced avgProb=${"%.3f".format(avg)} peakProb=${"%.3f".format(uttMaxProb)}")
                    onUtteranceEnd(durMs, endedPassive)
                }
            }
        }
    }
}
