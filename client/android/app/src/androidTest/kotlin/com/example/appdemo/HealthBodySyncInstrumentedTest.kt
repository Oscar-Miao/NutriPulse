package com.example.appdemo

import androidx.health.connect.client.changes.DeletionChange
import androidx.health.connect.client.changes.UpsertionChange
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.response.ChangesResponse
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.time.TimeRangeFilter
import androidx.health.connect.client.units.Mass
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.example.appdemo.core.device_adapters.HealthBodySyncAdapter
import com.example.appdemo.core.device_adapters.HealthConnectAdapter
import com.example.appdemo.core.device_adapters.HealthSyncException
import java.io.IOException
import java.time.Instant
import java.time.temporal.ChronoUnit
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class HealthBodySyncInstrumentedTest {
    private val now = Instant.parse("2020-02-01T00:00:00Z")
    private fun weight(id: String) = WeightRecord(time=Instant.parse("2020-01-10T00:00:00.000000001Z"),
        zoneOffset=null, weight=Mass.kilograms(70.0), metadata=HealthRecordFixtures.metadata(id, 1))
    private fun cursor() = JSONObject().put("phase", "CHANGES").put("changes_token", "base")
        .put("page_token", JSONObject.NULL).put("run_id", JSONObject.NULL).put("start_at", JSONObject.NULL)
        .put("end_at", now.toString()).put("history_mode", "all")
    private suspend fun page(cursor: JSONObject? = null, history: Boolean = true,
        token: suspend () -> String = { "base" },
        records: suspend (TimeRangeFilter, String?) -> ReadRecordsResponse<WeightRecord> = { _, _ -> ReadRecordsResponse(emptyList(), null) },
        changes: suspend (String) -> ChangesResponse = { ChangesResponse(emptyList(), "tail", false, false) }) =
        HealthBodySyncAdapter.next("body_weight", WeightRecord::class, cursor, history, now, token, records, changes, HealthConnectAdapter::weightSample)

    @Test fun fullReadObtainsChangeTokenBeforeSnapshotAndCommitsOnlyAfterCatchup() = runBlocking {
        val calls = mutableListOf<String>()
        var range: TimeRangeFilter? = null
        val first = page(token={ calls.add("token"); "base" }, records={ filter, token ->
            calls.add("records"); range=filter; assertNull(token)
            ReadRecordsResponse(listOf(weight("one"), weight("two")), "second")
        })
        assertEquals(listOf("token", "records"), calls)
        assertNull(range!!.startTime)
        assertEquals(2, first.getJSONArray("samples").length())
        assertEquals("2020-01-10T00:00:00.000000001Z", first.getJSONArray("samples").getJSONObject(0).getString("start_at"))
        val second = page(first.getJSONObject("after_cursor"), token={ error("must retain base token") }, records={ filter, token ->
            assertEquals(range, filter); assertEquals("second", token)
            ReadRecordsResponse(listOf(weight("three")), "")
        })
        assertFalse(second.getBoolean("complete"))
        assertEquals("CHANGES", second.getJSONObject("after_cursor").getString("phase"))
        val last = page(second.getJSONObject("after_cursor"), changes={ token ->
            assertEquals("base", token); ChangesResponse(emptyList(), "tail", false, false)
        })
        assertTrue(last.getBoolean("complete"))
        assertTrue(last.getJSONObject("after_cursor").isNull("run_id"))
    }

    @Test fun failedPageLeavesItsCommittedCursorReusableWithoutRegeneratingToken() = runBlocking {
        val first = page(records={ _, _ -> ReadRecordsResponse(listOf(weight("one")), "second") })
        val cursor = first.getJSONObject("after_cursor")
        val encoded = cursor.toString()
        val expected = IOException("synthetic source failure")
        try {
            page(cursor, token={ error("must not create a new token") }, records={ _, _ -> throw expected })
            fail("Source read must propagate failure")
        } catch (failure: IOException) { assertSame(expected, failure) }
        assertEquals(encoded, cursor.toString())
    }

    @Test fun changePagePreservesUpsertAndDeletionOrderAndPlatformRecordIds() = runBlocking {
        val read = page(cursor(), changes={ ChangesResponse(listOf(UpsertionChange(weight("new")), DeletionChange("old")), "next", true, false) })
        val samples = read.getJSONArray("samples")
        assertEquals("hc-weight-new", samples.getJSONObject(0).getString("external_id"))
        assertEquals("hc-weight-old", samples.getJSONObject(1).getString("external_id"))
        assertTrue(samples.getJSONObject(1).getBoolean("deleted"))
        assertFalse(read.getBoolean("complete"))
        assertEquals("next", read.getJSONObject("after_cursor").getString("changes_token"))
    }

    @Test fun expiredChangeTokenRequiresExplicitRescanWithoutInventingReplacement() = runBlocking {
        val before = cursor()
        try {
            page(before, token={ error("must not silently replace expired cursor") },
                changes={ ChangesResponse(emptyList(), "expired", false, true) })
            fail("Expired cursor must be visible")
        } catch (failure: HealthSyncException) { assertEquals("HEALTH_CURSOR_EXPIRED", failure.code) }
        assertEquals("base", before.getString("changes_token"))
    }

    @Test fun limitedHistoryUsesExplicitThirtyDayWindowAndPermissionChangesStopRead() = runBlocking {
        page(history=false, records={ filter, _ ->
            assertEquals(now.minus(30, ChronoUnit.DAYS), filter.startTime)
            assertEquals(now, filter.endTime)
            ReadRecordsResponse(emptyList(), null)
        })
        try {
            page(cursor(), history=false, changes={ error("must not read with changed scope") })
            fail("History grant change must stop the old read")
        } catch (failure: HealthSyncException) { assertEquals("HEALTH_HISTORY_SCOPE_CHANGED", failure.code) }
    }

    @Test fun pendingPageIsEncryptedAndClearedWithHealthCategories() = runBlocking {
        check(InstrumentationRegistry.getArguments().getString("isolated_qa") == "true") { "Requires isolated QA emulator" }
        val context = InstrumentationRegistry.getInstrumentation().targetContext
        val store = SecureValues(context)
        val marker = "QA_BODY_PAGE_PRIVATE_SYNTHETIC"
        try {
            store.write("pending_body_sync", marker)
            assertFalse(context.getSharedPreferences("nutripulse_flutter", 0).getString("pending_body_sync", "")!!.contains(marker))
            store.clear("diet")
            assertEquals(marker, store.read("pending_body_sync"))
            store.clear("fitness")
            assertNull(store.read("pending_body_sync"))
            store.write("pending_body_sync", marker)
            store.clear("profile")
            assertNull(store.read("pending_body_sync"))
        } finally { store.write("pending_body_sync", null) }
    }
}
