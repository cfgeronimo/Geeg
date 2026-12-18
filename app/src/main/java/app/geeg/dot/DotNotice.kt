package app.geeg.dot

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context

/** A notification for a laptop job that came back while the app was not in front. Tapping it opens the app. */
object DotNotice {
    private const val CHANNEL = "geegee_jobs"

    fun post(context: Context, job: DotJob, text: String) {
        runCatching {
            val manager = context.getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(NotificationChannel(CHANNEL, "Laptop jobs", NotificationManager.IMPORTANCE_DEFAULT))
            val open = context.packageManager.getLaunchIntentForPackage(context.packageName)?.let {
                PendingIntent.getActivity(context, 0, it, PendingIntent.FLAG_IMMUTABLE)
            }
            val note = Notification.Builder(context, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_notify_chat)
                .setContentTitle(if (job.state == DotJob.State.DONE) "Done: ${job.title}" else "Didn't work: ${job.title}")
                .setContentText(text)
                .setStyle(Notification.BigTextStyle().bigText(text))
                .setAutoCancel(true)
                .setContentIntent(open)
                .build()
            manager.notify(job.id.hashCode(), note)
        }
    }
}
