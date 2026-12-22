package com.example.appdemo

import android.util.Base64
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.example.appdemo.core.database.CredentialReadException
import com.example.appdemo.core.database.SecureTokenStore
import org.junit.After
import org.junit.Assert.*
import org.junit.Test
import org.junit.runner.RunWith

@RunWith(AndroidJUnit4::class)
class SecureTokenStoreInstrumentedTest {
    private val context = InstrumentationRegistry.getInstrumentation().targetContext.createDeviceProtectedStorageContext()
    private val prefs = context.getSharedPreferences("nutripulse", 0)
    private val tokens = SecureTokenStore(context)

    @After fun cleanup() { tokens.write("") }

    @Test fun tokenIsEncryptedAndEmptyValueExplicitlyClearsBothRepresentations() {
        tokens.write("synthetic-token")
        assertEquals("synthetic-token", tokens.read())
        assertFalse(prefs.getString("server_token_cipher", null)!!.contains("synthetic-token"))
        prefs.edit().putString("server_token", "legacy-synthetic").commit()
        tokens.write("")
        assertFalse(prefs.contains("server_token_cipher"))
        assertFalse(prefs.contains("server_token"))
        assertEquals("", tokens.read())
    }

    @Test fun damagedCipherFailsWithCauseAndRemainsUntilExplicitlyCleared() {
        tokens.write("synthetic-token")
        val payload = Base64.decode(prefs.getString("server_token_cipher", null), Base64.NO_WRAP)
        payload[payload.lastIndex] = (payload.last().toInt() xor 1).toByte()
        val damaged = Base64.encodeToString(payload, Base64.NO_WRAP)
        prefs.edit().putString("server_token_cipher", damaged).commit()
        val error = assertThrows(CredentialReadException::class.java) { tokens.read() }
        assertNotNull(error.cause)
        assertEquals(damaged, prefs.getString("server_token_cipher", null))
    }

    @Test fun invalidEncodingIsNotTreatedAsAnEmptyCredential() {
        prefs.edit().putString("server_token_cipher", "!").commit()
        val error = assertThrows(CredentialReadException::class.java) { tokens.read() }
        assertNotNull(error.cause)
        assertEquals("!", prefs.getString("server_token_cipher", null))
    }

    @Test fun incompletePayloadIsReportedWithoutRemovingIt() {
        val encoded = Base64.encodeToString(ByteArray(12), Base64.NO_WRAP)
        prefs.edit().putString("server_token_cipher", encoded).commit()
        assertThrows(CredentialReadException::class.java) { tokens.read() }
        assertEquals(encoded, prefs.getString("server_token_cipher", null))
    }
}
