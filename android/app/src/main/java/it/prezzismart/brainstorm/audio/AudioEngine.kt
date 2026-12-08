package it.prezzismart.brainstorm.audio

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import android.util.Log
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.sqrt

data class AudioPacket(
    val pcm: ByteArray,
    val sampleRate: Int,
    val isFiller: Boolean = false
)

class AudioEngine(context: Context) {
    companion object {
        const val RECORD_SAMPLE_RATE = 16000
        // 512 campioni = 1024 byte = 32 ms: esattamente un frame Silero VAD
        private const val CHUNK_BYTES = 1024
    }

    private val audioManager =
        context.applicationContext.getSystemService(Context.AUDIO_SERVICE) as AudioManager

    private val recording = AtomicBoolean(false)
    private var recordThread: Thread? = null

    private val playbackRunning = AtomicBoolean(true)
    private val playbackQueue = LinkedBlockingQueue<AudioPacket>()
    private val playingNow = AtomicBoolean(false)
    // Generazione del playback: stopPlayback() la incrementa e il write loop del
    // pacchetto in corso si ferma al volo, invece di riscrivere i byte residui
    // che facevano "ripartire" l'audio appena fermato (finding #1).
    private val playbackGen = AtomicInteger(0)
    @Volatile
    private var currentTrack: AudioTrack? = null
    private var currentTrackSampleRate = 0
    private var aec: AcousticEchoCanceler? = null
    private var ns: NoiseSuppressor? = null

    private val playbackThread = Thread(::playbackLoop, "BrainstormPlayback").apply {
        isDaemon = true
        start()
    }

    @SuppressLint("MissingPermission")
    fun startRecording(
        onChunk: (ByteArray) -> Unit,
        onLevel: (Float) -> Unit
    ): Boolean {
        if (recording.getAndSet(true)) return true

        val minBuf = AudioRecord.getMinBufferSize(
            RECORD_SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(CHUNK_BYTES * 4)

        val recorder = AudioRecord(
            MediaRecorder.AudioSource.VOICE_COMMUNICATION,
            RECORD_SAMPLE_RATE,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
            minBuf
        )

        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            recording.set(false)
            return false
        }

        // Echo/noise cancellation hardware quando disponibile: indispensabile per il
        // barge-in (il micro non deve "sentire" la TTS uscita dallo speaker).
        releaseEffects()
        val sessionId = recorder.audioSessionId
        if (AcousticEchoCanceler.isAvailable()) {
            runCatching { AcousticEchoCanceler.create(sessionId) }.getOrNull()?.let { effect ->
                runCatching { effect.enabled = true }
                aec = effect
            }
        }
        if (NoiseSuppressor.isAvailable()) {
            runCatching { NoiseSuppressor.create(sessionId) }.getOrNull()?.let { effect ->
                runCatching { effect.enabled = true }
                ns = effect
            }
        }

        recordThread = Thread({
            val buf = ByteArray(CHUNK_BYTES)
            try {
                recorder.startRecording()
                while (recording.get()) {
                    val read = recorder.read(buf, 0, buf.size)
                    if (read > 0) {
                        val copy = buf.copyOf(read)
                        onChunk(copy)
                        onLevel(computeRmsNormalized(copy))
                    } else if (read < 0) {
                        // Errore AudioRecord (es. ERROR_DEAD_OBJECT, micro rubato
                        // da una telefonata): prima girava a vuoto per sempre con
                        // recording=true, e l'app non registrava piu' NULLA senza
                        // alcuna riga in log (finding #2, caso 02/12 07:49).
                        Log.e("AudioEngine", "AudioRecord.read errore $read: registro il thread audio")
                        break
                    }
                }
            } catch (e: Exception) {
                Log.e("AudioEngine", "recorder thread caduto", e)
            } finally {
                // Sempre: se il thread muore senza stopRecording(), recording
                // restava true e ogni startRecording() successiva tornava true
                // SENZA registrare nulla (finding #2).
                recording.set(false)
                try {
                    recorder.stop()
                } catch (_: Exception) {
                }
                releaseEffects()
                recorder.release()
                onLevel(0f)
            }
        }, "BrainstormRecorder").apply { start() }

        return true
    }

    fun stopRecording() {
        recording.set(false)
        recordThread?.join(500)
        recordThread = null
    }

    fun enqueuePlayback(pcm: ByteArray, sampleRate: Int, isFiller: Boolean = false) {
        if (pcm.isEmpty()) return
        playbackQueue.offer(AudioPacket(pcm, sampleRate, isFiller))
    }

    fun stopPlayback() {
        // Segna la nuova generazione PRIMA di svuotare la coda: il write loop
        // del pacchetto in corso si ferma al checkpoint (finding #1).
        playbackGen.incrementAndGet()
        playingNow.set(false)
        playbackQueue.clear()
        val track = currentTrack
        if (track != null) {
            try {
                track.pause()
                track.flush()
                track.play()
            } catch (_: Exception) {
            }
        }
    }

    fun release() {
        stopRecording()
        playbackRunning.set(false)
        playbackQueue.clear()
        playbackThread.interrupt()
        releaseTrack()
    }

    private fun playbackLoop() {
        while (playbackRunning.get()) {
            val packet = try {
                playbackQueue.take()
            } catch (_: InterruptedException) {
                break
            }

            val gen = playbackGen.get()
            try {
                playingNow.set(true)
                val track = ensureTrack(packet.sampleRate)
                var offset = 0
                while (offset < packet.pcm.size && playbackRunning.get() && gen == playbackGen.get()) {
                    val toWrite = (packet.pcm.size - offset).coerceAtMost(4096)
                    val written = track.write(packet.pcm, offset, toWrite)
                    if (written <= 0) break
                    offset += written
                }
            } catch (e: Exception) {
                Log.e("AudioEngine", "playback fallito, rilascio il track", e)
                releaseTrack()
            } finally {
                // SEMPRE: dopo un'eccezione AudioTrack playingNow restava true
                // per sempre e le Mani Libere mandavano ogni turno in cattura
                // passiva scartandolo dopo 20 s (finding #1).
                if (gen == playbackGen.get() && playbackQueue.isEmpty()) playingNow.set(false)
            }
        }
    }

    /** true se c'e' audio TTS in coda o in riproduzione (usato per il gating del VAD). */
    fun isPlaying(): Boolean = playingNow.get() || !playbackQueue.isEmpty()

    private fun ensureTrack(sampleRate: Int): AudioTrack {
        val existing = currentTrack
        if (existing != null && currentTrackSampleRate == sampleRate && existing.state == AudioTrack.STATE_INITIALIZED) {
            if (existing.playState != AudioTrack.PLAYSTATE_PLAYING) {
                existing.play()
            }
            return existing
        }

        releaseTrack()
        val minBuf = AudioTrack.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_OUT_MONO,
            AudioFormat.ENCODING_PCM_16BIT
        ).coerceAtLeast(8192)

        val track = AudioTrack.Builder()
            .setAudioAttributes(
                // USAGE_MEDIA: il TTS deve uscire FORTE (stesso canale di YouTube).
                // VOICE_COMMUNICATION lo teneva nel canale chiamata, ovattato e a
                // volume limitato (era la causa del "si sente basso").
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRate)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(minBuf * 2)
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()

        track.play()
        currentTrack = track
        currentTrackSampleRate = sampleRate
        return track
    }

    private fun releaseEffects() {
        aec?.let { runCatching { it.enabled = false }; runCatching { it.release() } }
        aec = null
        ns?.let { runCatching { it.enabled = false }; runCatching { it.release() } }
        ns = null
    }

    private fun releaseTrack() {
        val track = currentTrack
        currentTrack = null
        currentTrackSampleRate = 0
        if (track != null) {
            try {
                track.stop()
                track.release()
            } catch (_: Exception) {
            }
        }
    }

    private fun computeRmsNormalized(pcm16: ByteArray): Float {
        if (pcm16.size < 2) return 0f
        var sum = 0.0
        val count = pcm16.size / 2
        for (i in 0 until count) {
            val lo = pcm16[i * 2].toInt() and 0xFF
            val hi = pcm16[i * 2 + 1].toInt()
            val sample = (hi shl 8) or lo
            sum += sample * sample
        }
        val rms = sqrt(sum / count)
        return (rms / 8000.0).toFloat().coerceIn(0f, 1f)
    }
}
