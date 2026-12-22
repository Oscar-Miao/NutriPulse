package com.example.appdemo

import android.Manifest
import android.app.AlarmManager
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat

/** One user-started rest reminder. No health details are placed in the notification. */
class RestReminder(private val context: Context) {
    private val alarms = context.getSystemService(AlarmManager::class.java)
    private val notifications = context.getSystemService(NotificationManager::class.java)

    init {
        notifications.createNotificationChannel(NotificationChannel(
            CHANNEL, "训练休息提醒", NotificationManager.IMPORTANCE_HIGH
        ))
    }

    fun permissions(): Map<String, Boolean> = mapOf(
        "notifications" to (notifications.areNotificationsEnabled() &&
            notifications.getNotificationChannel(CHANNEL).importance != NotificationManager.IMPORTANCE_NONE &&
            (Build.VERSION.SDK_INT < 33 || ContextCompat.checkSelfPermission(context,
                Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)),
        "exact_alarm" to (Build.VERSION.SDK_INT < 31 || alarms.canScheduleExactAlarms())
    )

    fun schedule(deadline: Long?): Boolean {
        val intent = PendingIntent.getBroadcast(context, ID,
            Intent(context, RestReminderReceiver::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        alarms.cancel(intent)
        notifications.cancel(ID)
        val allowed = permissions().values.all { it }
        if (deadline != null && deadline > System.currentTimeMillis() && allowed) {
            alarms.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, deadline, intent)
        }
        return allowed
    }

    fun notifyFinished() {
        if (permissions()["notifications"] != true) return
        val open = PendingIntent.getActivity(context, ID,
            Intent(context, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
        notifications.notify(ID, NotificationCompat.Builder(context, CHANNEL)
            .setSmallIcon(R.drawable.ic_rest_timer)
            .setContentTitle("休息结束")
            .setContentText("可以回到训练，准备下一组。")
            .setContentIntent(open)
            .setAutoCancel(true)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .build())
    }

    companion object {
        const val CHANNEL = "training_rest"
        const val ID = 7301
    }
}

class RestReminderReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        RestReminder(context).notifyFinished()
    }
}
