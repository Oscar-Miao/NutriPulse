package com.example.appdemo

import android.app.job.JobScheduler
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.example.appdemo.core.database.PhotoDraftStore
import org.junit.After
import org.junit.Before
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class PhotoDraftPolicyInstrumentedTest {
    private val context = InstrumentationRegistry.getInstrumentation().targetContext.createDeviceProtectedStorageContext()
    private val store = PhotoDraftStore(context)
    private val image = ByteArray(1200) { (it % 251).toByte() }

    @Before fun prepare() { context.filesDir.mkdirs(); store.clear(); store.setRetention(7) }
    @After fun cleanup() { store.clear(); store.setRetention(7) }

    @Test fun expiredDraftIsDeletedBeforeDecryptionAndItsJobIsRemoved() {
        store.save(image, "image/jpeg", "expiry-test")
        val scheduler = context.getSystemService(JobScheduler::class.java)
        assertTrue(scheduler.getPendingJob(PhotoDraftStore.EXPIRY_JOB)!!.isPersisted)
        val file = context.getFileStreamPath("nutripulse_scan_draft.enc")
        assertTrue(file.setLastModified(System.currentTimeMillis() - 8L * 24 * 60 * 60 * 1000))
        assertNull(store.load())
        assertFalse(file.exists())
        assertNull(scheduler.getPendingJob(PhotoDraftStore.EXPIRY_JOB))
    }

    @Test fun noRetentionDeletesExistingDraftAndRejectsNewSaves() {
        store.save(image, "image/jpeg", "delete-test")
        store.setRetention(0)
        assertFalse(store.exists())
        assertThrows(IllegalStateException::class.java) { store.save(image, "image/jpeg", "blocked") }
    }

    @Test fun longTermRetentionSurvivesAgeButShorteningPolicyCleansImmediately() {
        store.setRetention(-1)
        store.save(image, "image/jpeg", "long-term")
        val file = context.getFileStreamPath("nutripulse_scan_draft.enc")
        assertTrue(file.setLastModified(System.currentTimeMillis() - 8L * 24 * 60 * 60 * 1000))
        assertNotNull(store.load())
        assertNull(store.policy()["expires_at"])
        assertNull(context.getSystemService(JobScheduler::class.java).getPendingJob(PhotoDraftStore.EXPIRY_JOB))
        store.setRetention(7)
        assertNull(store.load())
    }

    @Test fun corruptedCipherIsReportedWithCauseAndCanBeExplicitlyRemoved() {
        store.save(image, "image/jpeg", "corrupt-test")
        val file = context.getFileStreamPath("nutripulse_scan_draft.enc")
        val bytes = file.readBytes()
        bytes[bytes.lastIndex] = (bytes.last().toInt() xor 1).toByte()
        file.writeBytes(bytes)
        val error = assertThrows(IllegalStateException::class.java) { store.load() }
        assertNotNull(error.cause)
        assertTrue(store.exists())
        store.clear()
        assertFalse(store.exists())
    }

    @Test fun missingRetryKeyIsNotSilentlyReplaced() {
        store.save(image, "image/jpeg", "known-key")
        context.getSharedPreferences("nutripulse_drafts", 0).edit().remove("scan_operation_key").commit()
        assertThrows(IllegalStateException::class.java) { store.load() }
        assertNull(context.getSharedPreferences("nutripulse_drafts", 0).getString("scan_operation_key", null))
    }

    @Test fun systemJobDeletesExpiredDraftWithoutOpeningTheApp() {
        assumeTrue("Only run on the disposable read-only QA emulator",
            InstrumentationRegistry.getArguments().getString("isolated_qa") == "true")
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val appContext = instrumentation.targetContext
        val local = PhotoDraftStore(appContext)
        local.clear()
        local.setRetention(7)
        local.save(image, "image/jpeg", "job-test")
        val file = appContext.getFileStreamPath("nutripulse_scan_draft.enc")
        assertTrue(file.setLastModified(System.currentTimeMillis() - 8L * 24 * 60 * 60 * 1000))
        val command = instrumentation.uiAutomation.executeShellCommand(
            "cmd jobscheduler run -f ${appContext.packageName} ${PhotoDraftStore.EXPIRY_JOB}")
        android.os.ParcelFileDescriptor.AutoCloseInputStream(command).use { stream ->
            assertTrue(stream.bufferedReader().readText().contains("Running job"))
        }
        val deadline = android.os.SystemClock.elapsedRealtime() + 5000
        while (file.exists() && android.os.SystemClock.elapsedRealtime() < deadline) Thread.sleep(50)
        assertFalse("JobService must remove the expired photo", file.exists())
        local.clear()
    }
}
