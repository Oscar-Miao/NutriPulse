package com.example.appdemo.core.device_adapters

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.changes.DeletionChange
import androidx.health.connect.client.changes.UpsertionChange
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.BodyFatRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.request.ChangesTokenRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.response.ChangesResponse
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.time.TimeRangeFilter
import java.time.Instant
import java.time.temporal.ChronoUnit
import java.util.UUID
import kotlin.reflect.KClass
import org.json.JSONArray
import org.json.JSONObject

class HealthSyncException(val code: String, message: String, cause: Throwable? = null) : IllegalStateException(message, cause)

object HealthBodySyncAdapter {
    internal fun permission(kind: String): String = when (kind) {
        "body_weight" -> HealthPermission.getReadPermission(WeightRecord::class)
        "body_fat" -> HealthPermission.getReadPermission(BodyFatRecord::class)
        else -> throw IllegalArgumentException("身体同步类型无效")
    }

    suspend fun checkAccess(context: Context, kind: String, historyMode: String) {
        val expected = permission(kind)
        require(historyMode in setOf("all", "recent")) { "身体同步历史授权范围无效" }
        val granted = HealthConnectClient.getOrCreate(context).permissionController.getGrantedPermissions()
        if (expected !in granted) throw HealthSyncException("HEALTH_PERMISSION_CHANGED", "该身体数据读取权限已撤销，未继续上传")
        if ((historyMode == "all") != (HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY in granted))
            throw HealthSyncException("HEALTH_HISTORY_SCOPE_CHANGED", "历史读取授权已变化，未继续上传；请确认授权后重新读取身体历史")
    }

    suspend fun read(context: Context, kind: String, cursor: JSONObject?): JSONObject {
        val expected = permission(kind)
        try {
            val client = HealthConnectClient.getOrCreate(context)
            val granted = client.permissionController.getGrantedPermissions()
            if (expected !in granted) throw HealthSyncException("HEALTH_PERMISSION_CHANGED", "该身体数据读取权限已撤销")
            val history = HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY in granted
            return when (kind) {
                "body_weight" -> next(kind, WeightRecord::class, cursor, history, Instant.now(),
                    { client.getChangesToken(ChangesTokenRequest(setOf(WeightRecord::class))) },
                    { range, token -> client.readRecords(ReadRecordsRequest(WeightRecord::class, range, pageSize=500, pageToken=token)) },
                    { client.getChanges(it) }, HealthConnectAdapter::weightSample)
                else -> next(kind, BodyFatRecord::class, cursor, history, Instant.now(),
                    { client.getChangesToken(ChangesTokenRequest(setOf(BodyFatRecord::class))) },
                    { range, token -> client.readRecords(ReadRecordsRequest(BodyFatRecord::class, range, pageSize=500, pageToken=token)) },
                    { client.getChanges(it) }, HealthConnectAdapter::fatSample)
            }
        } catch (error: HealthSyncException) {
            throw error
        } catch (error: Exception) {
            val code = if (error is SecurityException) "HEALTH_PERMISSION_CHANGED" else "HEALTH_READ_FAILED"
            throw HealthSyncException(code, "健康平台读取未完成，已保存的同步进度不会推进；请检查权限后继续", error)
        }
    }

    internal suspend fun <T : Record> next(kind: String, type: KClass<T>, cursor: JSONObject?, history: Boolean, now: Instant,
        token: suspend () -> String,
        records: suspend (TimeRangeFilter, String?) -> ReadRecordsResponse<T>,
        changes: suspend (String) -> ChangesResponse,
        sample: (T) -> JSONObject): JSONObject {
        val state = if (cursor == null) {
            val base = token()
            require(base.length in 1..65536) { "健康平台没有返回有效的变更起点" }
            JSONObject()
            .put("phase", "SNAPSHOT").put("changes_token", base).put("page_token", JSONObject.NULL)
            .put("run_id", UUID.randomUUID().toString().replace("-", ""))
            .put("start_at", if (history) JSONObject.NULL else now.minus(30, ChronoUnit.DAYS).toString())
            .put("end_at", now.toString()).put("history_mode", if (history) "all" else "recent")
        }
        else {
            require(cursor.keys().asSequence().toSet() == setOf("phase", "changes_token", "page_token", "run_id", "start_at", "end_at", "history_mode")) { "身体同步游标字段无效" }
            require(cursor.get("phase") in setOf("SNAPSHOT", "CHANGES") && cursor.get("history_mode") in setOf("all", "recent")) { "身体同步游标阶段无效" }
            for (field in listOf("changes_token", "page_token", "run_id", "start_at", "end_at")) {
                val value = cursor.get(field)
                require(value == JSONObject.NULL && field in setOf("page_token", "run_id", "start_at") || value is String && value.length in 1..65536) { "身体同步游标值无效" }
            }
            if (!cursor.isNull("run_id")) require(Regex("[0-9a-f]{32}").matches(cursor.getString("run_id"))) { "身体同步批次无效" }
            val end = Instant.parse(cursor.getString("end_at"))
            if (!cursor.isNull("start_at")) require(Instant.parse(cursor.getString("start_at")) < end) { "身体同步时间范围无效" }
            else require(cursor.getString("history_mode") == "all") { "近期读取缺少范围开始时刻" }
            if (cursor.getString("phase") == "SNAPSHOT") require(!cursor.isNull("page_token") && !cursor.isNull("run_id")) { "历史续传缺少页或批次" }
            else require(cursor.isNull("page_token")) { "变更流不能携带历史页游标" }
            if ((cursor.getString("history_mode") == "all") != history)
                throw HealthSyncException("HEALTH_HISTORY_SCOPE_CHANGED", "历史读取授权已变化，请重新读取身体历史")
            JSONObject(cursor.toString())
        }
        val output = JSONArray()
        val next = JSONObject(state.toString())
        val complete: Boolean
        if (state.getString("phase") == "SNAPSHOT") {
            val end = Instant.parse(state.getString("end_at"))
            val range = if (state.isNull("start_at")) TimeRangeFilter.before(end)
                else TimeRangeFilter.between(Instant.parse(state.getString("start_at")), end)
            val page = records(range, if (state.isNull("page_token")) null else state.getString("page_token"))
            require(page.records.size <= 500) { "健康历史页超出请求大小" }
            for (record in page.records) output.put(sample(record))
            if (page.pageToken.isNullOrEmpty()) next.put("phase", "CHANGES").put("page_token", JSONObject.NULL)
            else {
                require(page.pageToken != state.optString("page_token")) { "健康历史页游标没有推进" }
                next.put("page_token", page.pageToken)
            }
            complete = false  // Catch up changes observed since before the initial snapshot.
        } else {
            val page = changes(state.getString("changes_token"))
            if (page.changesTokenExpired) throw HealthSyncException("HEALTH_CURSOR_EXPIRED", "健康平台变更游标已过期，请重新读取身体历史；旧历史不会自动删除")
            require(page.changes.size <= 1000 && page.nextChangesToken.length in 1..65536) { "健康变更页格式无效" }
            for (change in page.changes) when (change) {
                is UpsertionChange -> {
                    require(type.java.isInstance(change.record)) { "健康变更页包含其他记录类型" }
                    output.put(sample(type.java.cast(change.record)))
                }
                is DeletionChange -> output.put(JSONObject().put("external_id", (if (kind == "body_weight") "hc-weight-" else "hc-fat-") + change.recordId)
                    .put("sample_type", kind).put("deleted", true))
            }
            require(!page.hasMore || page.nextChangesToken != state.getString("changes_token")) { "未完成的健康变更页没有推进游标" }
            next.put("changes_token", page.nextChangesToken)
            complete = !page.hasMore
            if (complete) next.put("run_id", JSONObject.NULL)
        }
        for (i in 0 until output.length()) {
            val row = output.getJSONObject(i)
            val prefix = if (kind == "body_weight") "hc-weight-" else "hc-fat-"
            val id = row.getString("external_id").removePrefix(prefix)
            require(id.length in 1..100 && id.none { it.code < 32 }) { "健康记录缺少可用的平台标识" }
        }
        return JSONObject().put("samples", output).put("after_cursor", next).put("complete", complete)
    }
}
