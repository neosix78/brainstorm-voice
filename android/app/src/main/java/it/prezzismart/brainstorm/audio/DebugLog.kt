package it.prezzismart.brainstorm.audio

import android.content.Context
import java.io.File
import java.io.FileOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * Debug logger leggero su file, dentro la cartella privata dell'app
 * (getExternalFilesDir: nessuna permission richiesta).
 *
 *   File Manager -> Android/data/it.prezzismart.brainstorm/files/debug/handsfree.log
 *
 * Serve a capire, sul dispositivo, perché il mani libere "non sente":
 * - il microfono sta davvero registrando (RMS > 0)?
 * - quali probabilità produce il VAD (media/max durante il parlato)?
 * - onUtteranceStart si attiva?
 */
class DebugLog(context: Context) {
    private val dir: File = File(context.getExternalFilesDir(null), "debug").apply { mkdirs() }
    private val file: File = File(dir, "handsfree.log")
    private val fmt = SimpleDateFormat("HH:mm:ss.SSS", Locale.US)
    private val io = Executors.newSingleThreadExecutor()

    private fun now() = fmt.format(Date())

    fun log(msg: String) {
        try {
            val line = "${now()} $msg\n"
            io.submit {
                synchronized(this) {
                    try {
                        FileOutputStream(file, true).use { it.write(line.toByteArray()) }
                    } catch (_: Exception) {}
                }
            }
        } catch (_: Exception) {}
    }

    fun clear() {
        io.submit { runCatching { file.writeText("") } }
    }

    fun release() {
        io.shutdown()
    }
}
