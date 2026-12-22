package com.example.appdemo

import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.BodyFatRecord
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.units.Mass
import androidx.health.connect.client.units.Percentage
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.example.appdemo.core.device_adapters.HealthConnectAdapter
import java.time.Instant
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class HealthBodyRecordsInstrumentedTest {
    private fun weight(id: String, time: String) = WeightRecord(
        time = Instant.parse(time), zoneOffset = null, weight = Mass.kilograms(70.0),
        metadata = HealthRecordFixtures.metadata(id, 3))

    @Test
    fun allPagesKeepMultipleMeasurementsOnTheSameDayAndTheirSources() = runBlocking {
        val earlier = weight("earlier", "2020-01-01T00:00:00.000000001Z")
        val later = weight("later", "2020-01-01T01:00:00Z")
        val tokens = mutableListOf<String?>()
        val result = HealthConnectAdapter.readAll<WeightRecord> { token ->
            tokens.add(token)
            if (token == null) ReadRecordsResponse(listOf(earlier), "second")
            else ReadRecordsResponse(listOf(later), "")
        }
        assertEquals(listOf(null, "second"), tokens)
        assertEquals(2, result.size)
        val first = HealthConnectAdapter.weightSample(result[0])
        val second = HealthConnectAdapter.weightSample(result[1])
        assertEquals(first.getString("local_date"), second.getString("local_date"))
        assertNotEquals(first.getString("external_id"), second.getString("external_id"))
        assertEquals("2020-01-01T00:00:00.000000001Z", first.getString("start_at"))
        val source = first.getJSONObject("source_metadata")
        assertEquals("earlier", source.getString("record_id"))
        assertEquals("qa.synthetic.scale", source.getString("app_id"))
        assertEquals(3L, source.getLong("client_record_version"))
        assertEquals("Scale", source.getJSONObject("device").getString("model"))
    }

    @Test
    fun failedLaterPagePropagatesWithoutReturningAPartialBodyHistory() = runBlocking {
        var calls = 0
        val expected = IllegalStateException("synthetic read failure")
        try {
            HealthConnectAdapter.readAll<WeightRecord> {
                calls++
                if (calls == 1) ReadRecordsResponse(listOf(weight("one", "2020-01-01T00:00:00Z")), "second")
                else throw expected
            }
            fail("A failed source read must not return a truncated successful history")
        } catch (failure: IllegalStateException) {
            assertSame(expected, failure)
        }
        assertEquals(2, calls)
    }

    @Test
    fun fatUsesItsOwnStableRecordAndOriginMetadata() {
        val record = BodyFatRecord(time = Instant.parse("2020-01-01T00:00:00.000000002Z"),
            zoneOffset = null, percentage = Percentage(21.0), metadata = HealthRecordFixtures.metadata("fat", 4))
        val sample = HealthConnectAdapter.fatSample(record)
        assertEquals("hc-fat-fat", sample.getString("external_id"))
        assertEquals("2020-01-01T00:00:00.000000002Z", sample.getString("start_at"))
        assertEquals(4L, sample.getJSONObject("source_metadata").getLong("client_record_version"))
    }
}
