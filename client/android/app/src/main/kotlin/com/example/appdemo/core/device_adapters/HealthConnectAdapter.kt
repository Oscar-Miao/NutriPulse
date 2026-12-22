package com.example.appdemo.core.device_adapters

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.HealthConnectFeatures
import androidx.health.connect.client.aggregate.AggregateMetric
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.ActiveCaloriesBurnedRecord
import androidx.health.connect.client.records.BodyFatRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.request.AggregateRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import com.example.appdemo.core.time.UserCalendar
import org.json.JSONArray
import org.json.JSONObject
import java.time.LocalDate

object HealthConnectAdapter {
    val permissions = setOf(
        HealthPermission.getReadPermission(ActiveCaloriesBurnedRecord::class),
        HealthPermission.getReadPermission(StepsRecord::class),
        HealthPermission.getReadPermission(HeartRateRecord::class),
        HealthPermission.getReadPermission(WeightRecord::class),
        HealthPermission.getReadPermission(BodyFatRecord::class),
    )

    fun requestedPermissions(context: Context): Set<String> {
        val features = HealthConnectClient.getOrCreate(context).features
        return if (features.getFeatureStatus(HealthConnectFeatures.FEATURE_READ_HEALTH_DATA_HISTORY) == HealthConnectFeatures.FEATURE_STATUS_AVAILABLE)
            permissions + HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY else permissions
    }

    suspend fun readRecentSamples(context: Context, granted: Set<String>,
                                  anchorDay: LocalDate): JSONArray {
        val client = HealthConnectClient.getOrCreate(context)
        val zone = UserCalendar.zone
        val today = anchorDay
        val result = JSONArray()
        val energyAllowed = granted.contains(HealthPermission.getReadPermission(ActiveCaloriesBurnedRecord::class))
        val stepsAllowed = granted.contains(HealthPermission.getReadPermission(StepsRecord::class))
        val metrics = mutableSetOf<AggregateMetric<*>>()
        if (stepsAllowed) metrics.add(StepsRecord.COUNT_TOTAL)
        for (offset in 6 downTo 0) {
            val day = today.minusDays(offset.toLong())
            val start = day.atStartOfDay(zone).toInstant()
            val end = day.plusDays(1).atStartOfDay(zone).toInstant()
            if (metrics.isNotEmpty()) {
                val aggregate = client.aggregate(AggregateRequest(
                    metrics = metrics, timeRangeFilter = TimeRangeFilter.between(start, end)))
                if (stepsAllowed) aggregate[StepsRecord.COUNT_TOTAL]?.let { steps ->
                    result.put(sample("hc-steps-$day", "steps", day, steps.toDouble(), start.toString()))
                }
            }
        }
        val start = today.minusDays(6).atStartOfDay(zone).toInstant()
        val end = today.plusDays(1).atStartOfDay(zone).toInstant()
        if (energyAllowed) {
            var token: String? = null
            var pages = 0
            do {
                val page = client.readRecords(ReadRecordsRequest(ActiveCaloriesBurnedRecord::class,
                    timeRangeFilter = TimeRangeFilter.between(start, end), pageSize = 500,
                    pageToken = token))
                for (record in page.records) {
                    val clippedStart = maxOf(record.startTime, start)
                    val clippedEnd = minOf(record.endTime, end)
                    if (clippedEnd <= clippedStart || record.energy.inKilocalories < 0) continue
                    val originalMillis = java.time.Duration.between(record.startTime, record.endTime)
                        .toMillis().toDouble().coerceAtLeast(1.0)
                    var cursor = clippedStart
                    while (cursor < clippedEnd) {
                        val day = cursor.atZone(zone).toLocalDate()
                        val nextDay = day.plusDays(1).atStartOfDay(zone).toInstant()
                        val segmentEnd = minOf(clippedEnd, nextDay)
                        val segmentMillis = java.time.Duration.between(cursor, segmentEnd).toMillis().toDouble()
                        val energy = record.energy.inKilocalories * segmentMillis / originalMillis
                        if (energy > 0) result.put(sample(
                            "hc-energy-${record.metadata.id}-$day", "active_energy", day,
                            energy, cursor.toString(), segmentEnd.toString()))
                        cursor = segmentEnd
                    }
                }
                token = page.pageToken
                pages++
                if (pages > 100) throw IllegalStateException("健康数据超过单次可同步上限，请缩短时间范围")
            } while (!token.isNullOrBlank())
        }
        if (granted.contains(HealthPermission.getReadPermission(HeartRateRecord::class))) {
            val heartEnd = java.time.Instant.now()
            val heartStart = heartEnd.minusSeconds(7200)
            val heartRates = readAll { page -> client.readRecords(ReadRecordsRequest(HeartRateRecord::class,
                timeRangeFilter = TimeRangeFilter.between(heartStart, heartEnd), pageSize = 500, pageToken = page)) }
            val recent = heartRates.flatMap { it.samples }.maxByOrNull { it.time }
            if (recent != null) {
                val day = recent.time.atZone(zone).toLocalDate()
                result.put(sample("hc-heart-$day", "heart_rate", day,
                    recent.beatsPerMinute.toDouble(), recent.time.toString()))
            }
        }
        return result
    }

    internal suspend fun <T : Record> readAll(readPage: suspend (String?) -> ReadRecordsResponse<T>): List<T> {
        val records = mutableListOf<T>()
        var token: String? = null
        do {
            val page = readPage(token)
            records.addAll(page.records)
            token = page.pageToken
        } while (!token.isNullOrEmpty())
        return records
    }

    internal fun weightSample(record: WeightRecord) = sample(
        "hc-weight-${record.metadata.id}", "body_weight", record.time.atZone(UserCalendar.zone).toLocalDate(),
        record.weight.inKilograms, record.time.toString()).put("source_metadata", source(record.metadata))

    internal fun fatSample(record: BodyFatRecord) = sample(
        "hc-fat-${record.metadata.id}", "body_fat", record.time.atZone(UserCalendar.zone).toLocalDate(),
        record.percentage.value, record.time.toString()).put("source_metadata", source(record.metadata))

    private fun source(metadata: Metadata) = JSONObject()
        .put("record_id", metadata.id.ifEmpty { null } ?: JSONObject.NULL)
        .put("app_id", metadata.dataOrigin.packageName.ifEmpty { null } ?: JSONObject.NULL)
        .put("last_modified_at", metadata.lastModifiedTime.toString())
        .put("client_record_id", metadata.clientRecordId ?: JSONObject.NULL)
        .put("client_record_version", metadata.clientRecordVersion)
        .put("recording_method", metadata.recordingMethod)
        .put("device", metadata.device?.let { device -> JSONObject()
            .put("type", device.type).put("manufacturer", device.manufacturer ?: JSONObject.NULL)
            .put("model", device.model ?: JSONObject.NULL) } ?: JSONObject.NULL)

    private fun sample(id: String, type: String, date: LocalDate, value: Double,
                       time: String, endTime: String? = null) =
        JSONObject().put("external_id", id).put("sample_type", type)
            .put("local_date", date.toString()).put("start_at", time).put("value", value).apply {
                if (endTime != null) put("end_at", endTime)
            }
}
