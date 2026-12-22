package com.example.appdemo

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock

/** Durable pending writes contain health details and stay encrypted on the device. */
class SecureValues(context: Context) {
    private companion object {
        // Acquire before dispatching I/O so a queued clear cannot be overtaken
        // by an earlier write, including across Activity instances.
        val operations = Mutex()
    }
    private val prefs = context.getSharedPreferences("nutripulse_flutter", Context.MODE_PRIVATE)
    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (store.getKey("nutripulse-flutter-values", null) as? SecretKey)?.let { return it }
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(KeyGenParameterSpec.Builder("nutripulse-flutter-values", KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
        }.generateKey()
    }
    suspend fun read(name: String): String? = operations.withLock {
        withContext(Dispatchers.IO) {
            val encoded = prefs.getString(name, null) ?: return@withContext null
            val data = Base64.decode(encoded, Base64.NO_WRAP)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, data.copyOfRange(0, 12)))
            String(cipher.doFinal(data.copyOfRange(12, data.size)), Charsets.UTF_8)
        }
    }
    suspend fun write(name: String, value: String?) = operations.withLock {
        withContext(Dispatchers.IO) {
            val editor = prefs.edit()
            if (value == null) editor.remove(name)
            else {
                val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.ENCRYPT_MODE, key())
                val bytes = cipher.iv + cipher.doFinal(value.toByteArray(Charsets.UTF_8))
                editor.putString(name, Base64.encodeToString(bytes, Base64.NO_WRAP))
            }
            check(editor.commit()) { "无法持久更新本机加密数据" }
        }
    }
    suspend fun clear(category: String) = operations.withLock {
        withContext(Dispatchers.IO) {
            val editor = prefs.edit()
            if (category == "all") editor.clear()
            else {
                val names = when (category) { "diet" -> listOf("pending_meal", "pending_water"); "fitness" -> listOf("pending_workout", "health_auto_sync", "pending_body_sync"); "profile" -> listOf("health_auto_sync", "pending_measurement", "pending_avatar", "pending_body_sync"); else -> emptyList() }
                names.forEach { editor.remove(it) }
                prefs.all.keys.filter { it.startsWith("chat:") || it.startsWith("read_snapshot:") }
                    .forEach { editor.remove(it) }
            }
            check(editor.commit()) { "无法持久清除本机个人数据" }
        }
    }
}
