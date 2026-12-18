package app.geeg.bridge

import java.nio.ByteBuffer
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * The values both sides compute while pairing, and the bytes a phone signs to open a session
 * (docs/PROTOCOL.md, sections 3 and 4). The laptop computes the same in Rust; fixed values for
 * both are in protocol/v1/examples.
 */
object PairingMath {
    /** The characters a one-time code is made of: digits and capitals without 0, 1, I, L and O. */
    const val CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
    const val CODE_LENGTH = 8

    private val zero = byteArrayOf(0)

    private fun sha256(vararg parts: ByteArray): ByteArray {
        val digest = MessageDigest.getInstance("SHA-256")
        parts.forEach(digest::update)
        return digest.digest()
    }

    /**
     * The code as the owner typed it, made ready to use: letters become capitals, and the spaces
     * the laptop shows between the two groups are dropped. Null when it is not a code.
     */
    fun normalizeCode(typed: String): String? {
        val code = typed.filterNot { it.isWhitespace() }.uppercase()
        return code.takeIf { it.length == CODE_LENGTH && it.all(CODE_ALPHABET::contains) }
    }

    /** The fingerprint of the laptop's certificate: SHA-256 of its DER form. */
    fun fingerprint(certificateDer: ByteArray): ByteArray = sha256(certificateDer)

    /** A device's id: the first 16 bytes of SHA-256 of its public key, as 32 hexadecimal characters. */
    fun deviceId(publicKeyDer: ByteArray): String = sha256(publicKeyDer).copyOf(16).toHex()

    /**
     * The six digits the owner compares on both screens: SHA-256 of `geeg-pair-v1`, a zero byte,
     * the fingerprint, the public key and the code; the first four bytes as an unsigned
     * big-endian number, modulo 1,000,000.
     */
    fun checkString(fingerprint: ByteArray, publicKeyDer: ByteArray, code: String): String {
        val digest = sha256("geeg-pair-v1".toByteArray(Charsets.US_ASCII), zero, fingerprint, publicKeyDer, code.toByteArray(Charsets.US_ASCII))
        val number = ByteBuffer.wrap(digest, 0, 4).int.toLong() and 0xffffffffL
        return (number % 1_000_000).toString().padStart(6, '0')
    }

    /**
     * What the phone sends in `pair.confirm`: HMAC-SHA-256 over `geeg-pair-confirm-v1`, a zero
     * byte, the fingerprint, the public key and the pairing id. The key is SHA-256 of
     * `geeg-pair-key-v1`, a zero byte and the code.
     */
    fun keyedHash(fingerprint: ByteArray, publicKeyDer: ByteArray, code: String, pairingId: String): String {
        val key = sha256("geeg-pair-key-v1".toByteArray(Charsets.US_ASCII), zero, code.toByteArray(Charsets.US_ASCII))
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        mac.update("geeg-pair-confirm-v1".toByteArray(Charsets.US_ASCII))
        mac.update(zero)
        mac.update(fingerprint)
        mac.update(publicKeyDer)
        mac.update(pairingId.toByteArray(Charsets.US_ASCII))
        return mac.doFinal().toHex()
    }

    /**
     * The bytes a device signs to open a session: `geeg-proof-v1`, a zero byte, the challenge,
     * the fingerprint, the device id as its ASCII text, and the version as four bytes,
     * big-endian. Every part has a fixed length.
     */
    fun proofMessage(nonce: ByteArray, fingerprint: ByteArray, deviceId: String, version: Int): ByteArray {
        require(nonce.size == 32 && fingerprint.size == 32 && deviceId.length == 32) { "a proof is made of parts of fixed length" }
        return "geeg-proof-v1".toByteArray(Charsets.US_ASCII) + zero + nonce + fingerprint +
            deviceId.toByteArray(Charsets.US_ASCII) + ByteBuffer.allocate(4).putInt(version).array()
    }
}

fun ByteArray.toHex(): String = joinToString("") { "%02x".format(it) }

/** Reads lowercase hexadecimal. Null for anything else. */
fun String.hexToBytes(): ByteArray? {
    if (length % 2 != 0 || any { it !in "0123456789abcdef" }) return null
    return ByteArray(length / 2) { substring(it * 2, it * 2 + 2).toInt(16).toByte() }
}
