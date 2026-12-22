package com.example.appdemo

import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import java.io.File
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.async
import kotlinx.coroutines.joinAll
import kotlinx.coroutines.launch
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class SecureValuesInstrumentedTest {
    @Test
    fun queuedWritesAcrossInstancesCannotRestoreSnapshotsAfterClear() = runBlocking {
        val context = InstrumentationRegistry.getInstrumentation().targetContext
            .createDeviceProtectedStorageContext()
        val first = SecureValues(context)
        val second = SecureValues(context)
        val prefs = context.getSharedPreferences("nutripulse_flutter", 0)
        try {
            val writes = (0 until 12).map { index ->
                launch(start = CoroutineStart.UNDISPATCHED) {
                    first.write("read_snapshot:profile:$index", "synthetic queued private data")
                }
            }
            val cleared = async(start = CoroutineStart.UNDISPATCHED) { second.clear("profile") }
            writes.joinAll()
            cleared.await()
            for (index in 0 until 12) assertNull(first.read("read_snapshot:profile:$index"))
            assertFalse(File(context.dataDir, "shared_prefs/nutripulse_flutter.xml").readText().contains("read_snapshot"))
        } finally {
            prefs.edit().clear().commit()
        }
    }

    @Test
    fun snapshotsAreEncryptedAndEveryPersonalCategoryInvalidatesThem() = runBlocking {
        // This storage area is separate from the running app's personal values.
        val context = InstrumentationRegistry.getInstrumentation().targetContext
            .createDeviceProtectedStorageContext()
        val store = SecureValues(context)
        val prefs = context.getSharedPreferences("nutripulse_flutter", 0)
        try {
            for (category in listOf("diet", "fitness", "profile", "agent", "all")) {
                val key = "read_snapshot:diet:http://127.0.0.1:8791"
                val payload = "{\"private\":\"synthetic health data\"}"
                store.write(key, payload)
                store.write("pending_measurement", payload)
                store.write("pending_avatar", payload)
                assertEquals(payload, store.read(key))
                assertFalse(prefs.getString(key, null)!!.contains("synthetic"))
                assertFalse(prefs.getString("pending_avatar", null)!!.contains("synthetic"))
                val disk = File(context.dataDir, "shared_prefs/nutripulse_flutter.xml")
                assertTrue(disk.readText().contains("pending_avatar"))
                assertFalse(disk.readText().contains("synthetic"))
                store.clear(category)
                assertNull(store.read(key))
                if (category in listOf("profile", "all")) assertNull(store.read("pending_measurement"))
                else assertEquals(payload, store.read("pending_measurement"))
                if (category in listOf("profile", "all")) assertNull(store.read("pending_avatar"))
                else assertEquals(payload, store.read("pending_avatar"))
                assertEquals(category !in listOf("profile", "all"), disk.readText().contains("pending_avatar"))
            }
        } finally {
            prefs.edit().clear().commit()
        }
    }
}
