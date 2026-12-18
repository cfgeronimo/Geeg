package app.geeg.bridge

import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/**
 * The bridge's own key: ECDSA on P-256. The private half never leaves this interface, so on a
 * phone it can live in the Android Keystore, where it cannot be exported (docs/adr/0008,
 * point 22). The Keystore does not exist in a JVM test; those use [MemoryIdentity].
 */
interface Identity {
    /** The public key as DER SubjectPublicKeyInfo: 91 bytes, with the point uncompressed. */
    val publicKeyDer: ByteArray

    /** Where the private key is kept, as the manifest reports it: `keystore` or `file`. */
    val keyStorage: String

    /** Signs with ECDSA and SHA-256. The signature is in DER form. */
    fun sign(message: ByteArray): ByteArray

    /** The id that follows from the public key. */
    val deviceId: String get() = PairingMath.deviceId(publicKeyDer)
}

/** A P-256 key held in memory, for tests on the JVM. It is gone when the program ends. */
class MemoryIdentity(private val keys: KeyPair = generate()) : Identity {
    override val publicKeyDer: ByteArray = keys.public.encoded
    override val keyStorage: String = "file"

    override fun sign(message: ByteArray): ByteArray =
        Signature.getInstance("SHA256withECDSA").run {
            initSign(keys.private)
            update(message)
            sign()
        }

    companion object {
        fun generate(): KeyPair =
            KeyPairGenerator.getInstance("EC").run {
                initialize(ECGenParameterSpec("secp256r1"))
                generateKeyPair()
            }
    }
}
