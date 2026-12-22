package com.example.appdemo

import android.app.NotificationManager
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class RestReminderInstrumentedTest {
    @Test
    fun scheduledAlarmPostsNotificationAndCancellationRemovesIt() {
        // Run only on the isolated QA emulator with notification and exact-alarm
        // permissions explicitly granted, as described in the PRD audit.
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val reminder = RestReminder(context)
        val notifications = context.getSystemService(NotificationManager::class.java)
        assertTrue("Grant QA notification and exact-alarm permissions first",
            reminder.permissions().values.all { it })
        try {
            assertTrue(reminder.schedule(System.currentTimeMillis() + 1500))
            val until = System.currentTimeMillis() + 10_000
            while (notifications.activeNotifications.none { it.id == RestReminder.ID } &&
                System.currentTimeMillis() < until) Thread.sleep(100)
            val posted = notifications.activeNotifications.single { it.id == RestReminder.ID }
            assertEquals("休息结束", posted.notification.extras.getString("android.title"))
            reminder.schedule(null)
            assertFalse(notifications.activeNotifications.any { it.id == RestReminder.ID })
        } finally {
            reminder.schedule(null)
        }
    }
}
