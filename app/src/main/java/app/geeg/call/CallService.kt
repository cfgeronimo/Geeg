package app.geeg.call

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.os.PowerManager

/**
 * Keeps a live call going with the screen off: a microphone foreground service (Android silences
 * the mic for apps in the background otherwise) plus a partial wake lock. It does no work itself;
 * the call runs where it always did. Started when a call starts, stopped when it ends.
 */
class CallService : Service() {
    private var lock: PowerManager.WakeLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        app.geeg.laptop.HandoffMeta.inCall = true
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(NotificationChannel(CHANNEL, "Voice call", NotificationManager.IMPORTANCE_LOW))
        val open = packageManager.getLaunchIntentForPackage(packageName)?.let {
            android.app.PendingIntent.getActivity(this, 0, it, android.app.PendingIntent.FLAG_IMMUTABLE)
        }
        val note: Notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_sys_phone_call)
            .setContentTitle("On a call with ${applicationInfo.loadLabel(packageManager)}")
            .setContentText("Say \"bye\" to hang up.")
            .setOngoing(true)
            .setContentIntent(open)
            .build()
        if (android.os.Build.VERSION.SDK_INT >= 30) {
            startForeground(ID, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(ID, note)
        }
        if (lock == null) {
            lock = getSystemService(PowerManager::class.java)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "geeg:call")
                .apply { acquire(MAX_CALL_MILLIS) }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        app.geeg.laptop.HandoffMeta.inCall = false
        lock?.takeIf { it.isHeld }?.release()
        lock = null
        super.onDestroy()
    }

    companion object {
        private const val CHANNEL = "geeg_call"
        private const val ID = 4012
        private const val MAX_CALL_MILLIS = 2 * 60 * 60 * 1000L

        fun start(context: Context) {
            runCatching { context.startForegroundService(Intent(context, CallService::class.java)) }
                .onFailure { CallLog.problem("call service did not start", it) }
        }

        fun stop(context: Context) {
            context.stopService(Intent(context, CallService::class.java))
        }
    }
}
