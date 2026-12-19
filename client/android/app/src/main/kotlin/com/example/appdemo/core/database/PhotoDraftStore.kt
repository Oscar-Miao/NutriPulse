package com.example.appdemo.core.database

import android.content.Context
import android.content.ComponentName
import android.app.job.JobInfo
import android.app.job.JobScheduler
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import java.security.KeyStore
import java.security.GeneralSecurityException

/** One encrypted, private photo draft; the original is never kept by the server. */
class PhotoDraftStore(private val context: Context) {
    private val fileName = "nutripulse_scan_draft.enc"
    private val prefs = context.getSharedPreferences("nutripulse_drafts", Context.MODE_PRIVATE)
    private val alias = "nutripulse-photo-draft"
    private val scheduler = context.getSystemService(JobScheduler::class.java)

    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey(alias, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(KeyGenParameterSpec.Builder(alias,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256).build())
        return generator.generateKey()
    }

    fun exists(): Boolean = context.getFileStreamPath(fileName).exists()

    fun policy(): Map<String, Any?> = synchronized(lock) {
        cleanupExpired()
        if (exists() && scheduler.getPendingJob(EXPIRY_JOB) == null) scheduleExpiry()
        mapOf("retention_days" to prefs.getInt("photo_retention_days", 7),
            "has_draft" to exists(), "expires_at" to expiresAt())
    }

    fun setRetention(days: Int) = synchronized(lock) {
        require(days in setOf(-1, 0, 7)) { "照片保留天数无效" }
        val previous = prefs.getInt("photo_retention_days", 7)
        prefs.edit().putInt("photo_retention_days", days).apply()
        cleanupExpired()
        if (previous != days || (exists() && scheduler.getPendingJob(EXPIRY_JOB) == null)) scheduleExpiry()
    }

    private fun expiresAt(): Long? {
        if (!exists() || prefs.getInt("photo_retention_days", 7) == -1) return null
        return context.getFileStreamPath(fileName).lastModified() + 7L * 24 * 60 * 60 * 1000
    }

    fun cleanupExpired() = synchronized(lock) {
        if (exists() && (prefs.getInt("photo_retention_days", 7) == 0 ||
            (expiresAt()?.let { it <= System.currentTimeMillis() } == true))) clear()
    }

    fun scheduleExpiry() = synchronized(lock) {
        scheduler.cancel(EXPIRY_JOB)
        val deadline = expiresAt() ?: return@synchronized
        val job = JobInfo.Builder(EXPIRY_JOB, ComponentName(context, PhotoDraftExpiryJob::class.java))
            .setMinimumLatency((deadline - System.currentTimeMillis()).coerceAtLeast(0))
            .setPersisted(true).build()
        check(scheduler.schedule(job) == JobScheduler.RESULT_SUCCESS) { "无法安排照片到期清理，请重开应用检查" }
    }

    fun save(image: ByteArray, mime: String, operationKey: String) = synchronized(lock) {
        check(prefs.getInt("photo_retention_days", 7) != 0) { "照片保留已关闭，可直接手工记录" }
        require(image.size <= 3_500_000 && mime in setOf("image/jpeg", "image/png", "image/webp"))
        require(operationKey.isNotBlank())
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        context.openFileOutput(fileName, Context.MODE_PRIVATE).use { output ->
            output.write(cipher.iv + cipher.doFinal(image))
        }
        prefs.edit().putString("photo_mime", mime).putString("scan_operation_key", operationKey).apply()
        scheduleExpiry()
    }

    fun load(): Triple<ByteArray, String, String>? = synchronized(lock) {
        cleanupExpired()
        if (!exists()) return@synchronized null
        if (scheduler.getPendingJob(EXPIRY_JOB) == null) scheduleExpiry()
        try {
            val bytes = context.openFileInput(fileName).use { it.readBytes() }
            check(bytes.size > 12) { "照片草稿文件不完整，请删除后重新选择照片" }
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes.copyOfRange(0, 12)))
            val operationKey = checkNotNull(prefs.getString("scan_operation_key", null)) { "照片草稿缺少重试标识，请删除后重试" }
            Triple(cipher.doFinal(bytes.copyOfRange(12, bytes.size)),
                checkNotNull(prefs.getString("photo_mime", null)) { "照片草稿缺少格式信息，请删除后重试" }, operationKey)
        } catch (error: GeneralSecurityException) {
            throw IllegalStateException("照片草稿无法解密，请在隐私设置中删除后重试", error)
        }
    }

    fun clear() = synchronized(lock) {
        if (exists()) check(context.deleteFile(fileName)) { "照片草稿删除失败" }
        prefs.edit().remove("photo_mime").remove("scan_operation_key").apply()
        scheduler.cancel(EXPIRY_JOB)
    }

    companion object {
        const val EXPIRY_JOB = 7302
        private val lock = Any()
    }
}
