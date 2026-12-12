package app.geeg.keys

import java.security.GeneralSecurityException

/** Encrypts small secrets. The returned blob holds everything needed to decrypt except the key. */
interface SecretCipher {
    @Throws(GeneralSecurityException::class)
    fun encrypt(plaintext: ByteArray): ByteArray

    /** Throws [GeneralSecurityException] when the blob is damaged or the key that made it is gone. */
    @Throws(GeneralSecurityException::class)
    fun decrypt(blob: ByteArray): ByteArray
}
