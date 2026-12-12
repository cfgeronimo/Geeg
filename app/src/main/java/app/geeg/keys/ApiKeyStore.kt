package app.geeg.keys

import android.content.Context
import android.content.SharedPreferences
import app.geeg.providers.Provider
import java.security.GeneralSecurityException
import java.util.Base64

/**
 * Keeps one API key per provider. Only the cipher's output (IV + ciphertext) is written to disk.
 * Calls do disk and Keystore work, so keep them off the main thread.
 */
class ApiKeyStore(context: Context, private val cipher: SecretCipher = KeystoreCipher()) {

    private val prefs: SharedPreferences =
        context.getSharedPreferences(FILE_NAME, Context.MODE_PRIVATE)

    @Throws(GeneralSecurityException::class)
    fun set(provider: Provider, key: ApiKey) {
        val blob = cipher.encrypt(key.value.toByteArray(Charsets.UTF_8))
        prefs.edit().putString(provider.name, Base64.getEncoder().encodeToString(blob)).commit()
    }

    fun clear(provider: Provider) {
        prefs.edit().remove(provider.name).commit()
    }

    fun has(provider: Provider): Boolean = get(provider) != null

    /**
     * Returns the saved key, or null when there is none. An entry that can no longer be decrypted
     * (damaged, or the Keystore key was lost) is removed and counts as no key.
     */
    fun get(provider: Provider): ApiKey? {
        val stored = prefs.getString(provider.name, null) ?: return null
        return try {
            val plaintext = cipher.decrypt(Base64.getDecoder().decode(stored))
            ApiKey(String(plaintext, Charsets.UTF_8))
        } catch (e: GeneralSecurityException) {
            discard(provider)
        } catch (e: IllegalArgumentException) {
            discard(provider)
        }
    }

    private fun discard(provider: Provider): ApiKey? {
        clear(provider)
        return null
    }

    private companion object {
        const val FILE_NAME = "geeg_keys"
    }
}
