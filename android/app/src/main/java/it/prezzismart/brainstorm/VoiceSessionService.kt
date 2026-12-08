package it.prezzismart.brainstorm

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat

/**
 * Keep-alive della sessione vocale: mentre la sessione è viva (mani libere attive
 * o Coach) il telefono NON deve spegnere la CPU né congelare il processo quando lo
 * schermo va in standby — altrimenti microfono e WebSocket muoiono in background
 * (requisito 25/11: il servizio non deve morire se il display si spegne).
 *
 * Tipo `microphone`: con questa dichiarazione Android consente l'uso del microfono
 * anche con attività non in primo piano (foreground service while-in-use).
 * Il wake lock parziale impedisce al CPU suspend di congelare il thread audio.
 */
class VoiceSessionService : Service() {

    companion object {
        const val CHANNEL_ID = "brainstorm_session"
        const val NOTIFICATION_ID = 42

        private var wakeLock: PowerManager.WakeLock? = null
    }

    override fun onCreate() {
        super.onCreate()
        val nm = getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            nm.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "Sessione vocale", NotificationManager.IMPORTANCE_LOW)
            )
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // Restart STICKY del sistema (processo ucciso in basso memoria): l'intent
        // e' null e il controller NON esiste piu' — il servizio sarebbe rimasto
        // orfano col wake lock da 10 h senza alcuna sessione. Meglio morire: il
        // controller riavvia tutto quando l'app riapre (finding #20.2).
        if (intent == null && flags != 0) {
            stopSelf()
            return START_NOT_STICKY
        }
        // Su Android 14+ un FGS di tipo MICROPHONE senza RECORD_AUDIO gia concessa
        // lancia una SecurityException NON catturata: l'app crashava subito
        // all'apertura dopo un'installazione pulita (permessi azzerati, fix 25/11).
        val hasMic = ContextCompat.checkSelfPermission(
            this, Manifest.permission.RECORD_AUDIO
        ) == PackageManager.PERMISSION_GRANTED
        if (!hasMic) {
            // Niente microfono = niente servizio: il controller lo riavvierà da
            // syncVoiceService() appena il permesso viene concesso.
            stopSelf()
            return START_NOT_STICKY
        }
        val notification = NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("Brainstorm Voice — sessione attiva")
            .setContentText("Microfono in ascolto. Apri l'app per fermare.")
            .setSmallIcon(R.drawable.ic_launcher_foreground)
            .setOngoing(true)
            .build()
        val started = runCatching {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
        }.isSuccess
        if (!started) {
            // OEM che negano il type microphone (battery saver aggressivo, ecc.):
            // meglio senza keep-alive che un crash del processo.
            stopSelf()
            return START_NOT_STICKY
        }
        acquireWakeLock()
        return START_STICKY
    }

    private fun acquireWakeLock() {
        if (wakeLock?.isHeld == true) return
        val pm = getSystemService(PowerManager::class.java)
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "brainstorm:voice-session").let {
            it.setReferenceCounted(false)
            runCatching { it.acquire(10 * 60 * 60 * 1000L) /* cap 10h, anti-scolo */ }
            it
        }
    }

    override fun onDestroy() {
        runCatching { wakeLock?.release() }
        wakeLock = null
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null
}
