package app.geeg.bridge

import java.io.File
import java.security.KeyFactory
import java.security.Signature
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The same fixed values and the same examples as the Rust tests, so the two programs read the
 * protocol the same way (docs/TEST_PLAN.md, section 5, Gate 3, "Pairing"; section 6).
 */
class ProtocolTest {
    private fun JsonObject.text(name: String) = this[name]!!.jsonPrimitive.content

    private val vectors = (Repo.json("examples/pairing-vectors.json")["vectors"] as JsonArray).map { it as JsonObject }

    @Test
    fun `the fixed vectors give the same check string, keyed hash and device id as on the laptop`() {
        assertTrue(vectors.size >= 3)
        for (vector in vectors) {
            val fingerprint = vector.text("fingerprint").hexToBytes()!!
            val publicKey = Base64.getDecoder().decode(vector.text("public_key"))
            val name = vector.text("name")
            assertEquals(name, vector.text("check_string"), PairingMath.checkString(fingerprint, publicKey, vector.text("code")))
            assertEquals(name, vector.text("keyed_hash"), PairingMath.keyedHash(fingerprint, publicKey, vector.text("code"), vector.text("pairing_id")))
            assertEquals(name, vector.text("device_id"), PairingMath.deviceId(publicKey))
        }
    }

    @Test
    fun `the code alphabet is the laptop's, and has no look-alike letters`() {
        assertEquals(Repo.json("examples/pairing-vectors.json").text("code_alphabet"), PairingMath.CODE_ALPHABET)
        assertTrue("0O1IL".none(PairingMath.CODE_ALPHABET::contains))
    }

    @Test
    fun `a typed code is made ready, and anything else is not a code`() {
        assertEquals("K7M2QX9D", PairingMath.normalizeCode("K7M2QX9D"))
        assertEquals("K7M2QX9D", PairingMath.normalizeCode(" k7m2 qx9d "))
        for (bad in listOf("", "K7M2QX9", "K7M2QX9DD", "K7M2QX9O", "K7M2QX91", "K7M2-QX9D")) {
            assertNull(bad, PairingMath.normalizeCode(bad))
        }
    }

    @Test
    fun `a changed certificate, key or code changes the check string`() {
        val first = vectors[0]
        val fingerprint = first.text("fingerprint").hexToBytes()!!
        val publicKey = Base64.getDecoder().decode(first.text("public_key"))
        val honest = PairingMath.checkString(fingerprint, publicKey, first.text("code"))
        val otherCertificate = fingerprint.copyOf().also { it[0] = (it[0].toInt() xor 1).toByte() }
        val otherKey = MemoryIdentity().publicKeyDer
        assertFalse(honest == PairingMath.checkString(otherCertificate, publicKey, first.text("code")))
        assertFalse(honest == PairingMath.checkString(fingerprint, otherKey, first.text("code")))
        assertFalse(honest == PairingMath.checkString(fingerprint, publicKey, "K7M2QX9E"))
    }

    @Test
    fun `the bytes a phone signs are the ones in the fixed vector, and its signature verifies here`() {
        val file = Repo.json("examples/proof-vectors.json")
        for (vector in (file["vectors"] as JsonArray).map { it as JsonObject }) {
            val publicKey = Base64.getDecoder().decode(vector.text("public_key"))
            val message = PairingMath.proofMessage(
                Base64.getDecoder().decode(vector.text("nonce")),
                vector.text("fingerprint").hexToBytes()!!,
                vector.text("device_id"),
                vector["version"]!!.jsonPrimitive.int,
            )
            assertEquals(vector.text("message"), message.toHex())
            assertTrue(verifies(publicKey, message, Base64.getDecoder().decode(vector.text("signature"))))
        }
    }

    @Test
    fun `an identity signs what the laptop's check accepts, and its key has the standard form`() {
        val identity = MemoryIdentity()
        assertEquals("a P-256 key as SubjectPublicKeyInfo, with the point uncompressed", 91, identity.publicKeyDer.size)
        assertEquals(32, identity.deviceId.length)
        val message = PairingMath.proofMessage(ByteArray(32) { 7 }, ByteArray(32) { 9 }, identity.deviceId, 1)
        val signature = identity.sign(message)
        assertTrue(verifies(identity.publicKeyDer, message, signature))
        assertFalse("another key's signature", verifies(MemoryIdentity().publicKeyDer, message, signature))
        val forOtherLaptop = PairingMath.proofMessage(ByteArray(32) { 7 }, ByteArray(32) { 8 }, identity.deviceId, 1)
        assertFalse("a proof made for another laptop", verifies(identity.publicKeyDer, forOtherLaptop, signature))
    }

    private fun verifies(publicKeyDer: ByteArray, message: ByteArray, signature: ByteArray): Boolean {
        val key = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(publicKeyDer))
        return Signature.getInstance("SHA256withECDSA").run {
            initVerify(key)
            update(message)
            verify(signature)
        }
    }

    // ---- the examples ----

    private fun examples(folder: String): List<File> = File(Repo.protocol, "examples/$folder").listFiles { file -> file.name.endsWith(".json") }!!.sortedBy { it.name }

    /** `session.hello.json` is checked against `session.schema.json`. */
    private fun stemOf(file: File): String = Schemas.stems.filter { file.name.startsWith("$it.") }.maxByOrNull { it.length } ?: error("no schema for ${file.name}")

    @Test
    fun `every valid example passes its schema`() {
        val files = examples("valid")
        assertTrue("only ${files.size} valid examples", files.size >= 41)
        val failures = files.mapNotNull { file -> Schemas.problems(stemOf(file), file.readText()).takeIf { it.isNotEmpty() }?.let { "${file.name}: $it" } }
        assertEquals(emptyList<String>(), failures)
    }

    @Test
    fun `every invalid example fails its schema`() {
        val files = examples("invalid")
        assertTrue("only ${files.size} invalid examples", files.size >= 68)
        val passed = files.filter { file -> Schemas.problems(stemOf(file), file.readText()).isEmpty() }.map { it.name }
        assertEquals("these should have failed", emptyList<String>(), passed)
    }

    @Test
    fun `there is a schema for each of the thirteen files`() {
        assertEquals(13, Schemas.stems.size)
    }

    @Test
    fun `a frame is read whatever fields a later laptop adds, and text that is not a frame is not`() {
        val read = Frame.parse(File(Repo.protocol, "examples/valid/frame.unknown-fields-are-ignored.json").readText())
        assertTrue(read != null)
        val state = Frame.parse(File(Repo.protocol, "examples/valid/task-messages.state-succeeded.json").readText())!!
        assertEquals("task.state", state.type)
        assertEquals("succeeded", state.text("state"))
        assertEquals(8000L, state.ageMs)
        assertArrayEquals(emptyArray<String>(), Schemas.frameProblems(state).toTypedArray())
        for (bad in listOf("", "not json", "[1,2]", """{"v":2,"type":"ack","msg_id":"x","body":{}}""", """{"v":1,"type":"ack","body":{}}""", """{"v":1,"type":"ack","msg_id":"x","body":[]}""")) {
            assertNull(bad, Frame.parse(bad))
        }
    }
}
