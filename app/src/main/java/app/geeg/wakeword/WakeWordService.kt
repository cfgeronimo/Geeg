package app.geeg.wakeword

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import app.geeg.MainActivity
import app.geeg.R
import app.geeg.call.CallLog
import app.geeg.call.PhoneMic
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible

/**
 * Keeps listening for "Hey Geeg" with the screen locked, in a microphone foreground service with
 * a quiet notification. It lets go of the microphone during a call and listens again afterwards.
 * On the wake word it opens a Geeg call, the same way the assistant button does.
 */
class WakeWordService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private var listening: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, getString(R.string.wake_channel), NotificationManager.IMPORTANCE_LOW))
        manager.createNotificationChannel(NotificationChannel(CHANNEL_WAKE, getString(R.string.wake_channel_wake), NotificationManager.IMPORTANCE_HIGH))
        val note = Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(getString(R.string.wake_listening))
            .setContentIntent(openGeeg(assist = false))
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 30) {
            startForeground(NOTE_ID, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTE_ID, note)
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (listening == null) {
            listening = scope.launch {
                // Listen only while no call has the microphone.
                combine(WakeWord.callActive, WakeWord.waking) { inCall, waking -> inCall || waking }
                    .collectLatest { busy -> if (!busy) listen() }
            }
        }
        return START_STICKY
    }

    private suspend fun listen() {
        val files = WakeWord.files(WakeWord.dir(this))
        if (!files.ready) {
            CallLog.problem("wake word: model files missing in ${files.dir.path}")
            stopSelf()
            return
        }
        val debounce = WakeDebounce()
        // A spotter that cannot start must not take Geeg down with it (it did, in a loop, on the N30).
        val made = try {
            WakeWordSpotter(files)
        } catch (e: RuntimeException) {
            CallLog.problem("wake word: the keyword spotter could not start", e)
            stopSelf()
            return
        }
        made.use { spotter ->
            val mic = PhoneMic()
            try {
                mic.start()
                CallLog.info("wake word: listening")
                val pcm = ShortArray(1_600) // 100 ms
                runInterruptible {
                    while (!Thread.currentThread().isInterrupted) {
                        val n = mic.read(pcm)
                        if (n <= 0) continue
                        val heard = spotter.accept(FloatArray(n) { pcm[it] / 32768f }) ?: continue
                        if (debounce.accept(System.currentTimeMillis())) {
                            CallLog.info("wake word: $heard")
                            wake()
                        }
                    }
                }
            } finally {
                mic.release()
            }
        }
    }

    /** Opens a call. A full-screen notification does it over the lock screen if a direct start is blocked. */
    private fun wake() {
        // Hand the microphone over at once; if no call takes it within 20 s, listen again.
        WakeWord.waking.value = true
        scope.launch {
            delay(20_000)
            WakeWord.waking.value = false
        }
        runCatching { startActivity(assistIntent()) }
        val note = Notification.Builder(this, CHANNEL_WAKE)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setContentTitle(getString(R.string.wake_heard))
            .setCategory(Notification.CATEGORY_CALL)
            .setFullScreenIntent(openGeeg(assist = true), true)
            .setContentIntent(openGeeg(assist = true))
            .setAutoCancel(true)
            .setTimeoutAfter(15_000)
            .build()
        getSystemService(NotificationManager::class.java).notify(WAKE_ID, note)
    }

    private fun assistIntent() = Intent(this, MainActivity::class.java)
        .setAction(Intent.ACTION_ASSIST)
        .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)

    private fun openGeeg(assist: Boolean): PendingIntent {
        val intent = if (assist) assistIntent() else Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        return PendingIntent.getActivity(this, if (assist) 1 else 0, intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    private companion object {
        const val CHANNEL = "wakeword"
        const val CHANNEL_WAKE = "wakeword_heard"
        const val NOTE_ID = 3101
        const val WAKE_ID = 3102
    }
}
