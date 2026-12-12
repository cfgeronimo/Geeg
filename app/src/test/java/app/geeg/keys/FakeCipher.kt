package app.geeg.keys

import javax.crypto.AEADBadTagException

/** Not real encryption: a marker plus XOR, enough to test the store without a device. */
class FakeCipher : SecretCipher {

    /** Simulates a Keystore key that was wiped: every decrypt fails. */
    var keyLost = false

    override fun encrypt(plaintext: ByteArray): ByteArray = MARKER + xor(plaintext)

    override fun decrypt(blob: ByteArray): ByteArray {
        if (keyLost || blob.size < MARKER.size || !blob.copyOf(MARKER.size).contentEquals(MARKER)) {
            throw AEADBadTagException("fake cipher cannot decrypt")
        }
        return xor(blob.copyOfRange(MARKER.size, blob.size))
    }

    private fun xor(bytes: ByteArray): ByteArray =
        ByteArray(bytes.size) { (bytes[it].toInt() xor 0x5A).toByte() }

    private companion object {
        val MARKER = "FAKEIV".toByteArray()
    }
}
