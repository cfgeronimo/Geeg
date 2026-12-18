package app.geeg.bridge

import java.io.ByteArrayInputStream
import java.io.File
import java.security.cert.CertificateException
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.Base64
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The bridge trusts one certificate by its fingerprint (docs/TEST_PLAN.md, Gate 3, "Auth": "on
 * the phone, a certificate that does not match the pin ends the connection"), and the chat path
 * never depends on the bridge (docs/adr/0011).
 */
class TrustTest {
    // Two self-signed certificates made for these tests. Their private keys were thrown away.
    private val certificateA = certificate(
        "MIIBgzCCASmgAwIBAgIUB1PSMGM30bG+dPG+7faIyzirg9IwCgYIKoZIzj0EAwIwFjEUMBIGA1UEAwwLZ2VlZy10ZXN0LWEwIBcNMjYxMjE4MjA1MDQ2WhgPMjEyNjExMjQyMDUwNDZaMBYxFDASBgNVBAMMC2dlZWctdGVzdC1hMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEzwAhu3pLSj9TTWbRwApgjPtMBhSTN94cIzrvPZpQefL7lMYTUyhHhDFNOuXeXuI3GS/HkvCC20H2VyJSzI99GqNTMFEwHQYDVR0OBBYEFAUHd22LGSXgLq7QwEw/OHpekPj2MB8GA1UdIwQYMBaAFAUHd22LGSXgLq7QwEw/OHpekPj2MA8GA1UdEwEB/wQFMAMBAf8wCgYIKoZIzj0EAwIDSAAwRQIgGrRa2mNMJrW9zbyHFito4JO1hOxSuVkDnXJGGDpigZICIQCX0mFRDZTb4aKOrjIU2r/bm8JHE8HlshAs/akf5unyRg==",
    )
    private val certificateB = certificate(
        "MIIBhDCCASmgAwIBAgIUPRBB5mVardhEjeJUF6GajDcftJIwCgYIKoZIzj0EAwIwFjEUMBIGA1UEAwwLZ2VlZy10ZXN0LWIwIBcNMjYxMjE4MjA1MDQ2WhgPMjEyNjExMjQyMDUwNDZaMBYxFDASBgNVBAMMC2dlZWctdGVzdC1iMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEQLC1+8hyk94Rs0fKp3URi+7oz6McC7uRBq8JCGayMaZGu/b752wkJ4xizZbMpuP2mjfi6GTFycEjbcnnTQCmFaNTMFEwHQYDVR0OBBYEFBv2235SB35GTxz8eUTucu3cDKQiMB8GA1UdIwQYMBaAFBv2235SB35GTxz8eUTucu3cDKQiMA8GA1UdEwEB/wQFMAMBAf8wCgYIKoZIzj0EAwIDSQAwRgIhAI0ahHs81owZHDX+Gfz7x6mosuB/rRb/63Y33ewgACJ7AiEA4h5cRirwtA9Ar/oGJmhFLUnzXpmYZfUP1E8z3Lo5aCc=",
    )

    private fun certificate(base64: String): X509Certificate =
        CertificateFactory.getInstance("X.509").generateCertificate(ByteArrayInputStream(Base64.getDecoder().decode(base64))) as X509Certificate

    @Test
    fun `the fingerprint is the SHA-256 of the certificate in DER form`() {
        assertEquals("314e11d88f446b9a3d552e3795288311e7a68f5459a1c976edfbab82956021ef", PairingMath.fingerprint(certificateA.encoded).toHex())
        assertEquals("23577e0f5c051dc78fedb3ed033b787e60e7fd65483e38930cfd086ced1360f3", PairingMath.fingerprint(certificateB.encoded).toHex())
    }

    @Test
    fun `the pinned certificate is accepted and any other ends the connection`() {
        val pin = PairingMath.fingerprint(certificateA.encoded)
        val trust = PinTrustManager(Trust.Pinned(pin))
        trust.checkServerTrusted(arrayOf(certificateA), "ECDHE_ECDSA")
        assertArrayEquals(pin, trust.seen)

        val other = PinTrustManager(Trust.Pinned(pin))
        assertThrows(PinMismatchException::class.java) { other.checkServerTrusted(arrayOf(certificateB), "ECDHE_ECDSA") }
        assertNull("a certificate that was refused is not remembered", other.seen)
        assertThrows(CertificateException::class.java) { other.checkServerTrusted(emptyArray(), "ECDHE_ECDSA") }
        assertThrows(CertificateException::class.java) { other.checkServerTrusted(null, "ECDHE_ECDSA") }
    }

    @Test
    fun `only the first certificate of what the laptop shows counts`() {
        val pin = PairingMath.fingerprint(certificateA.encoded)
        val trust = PinTrustManager(Trust.Pinned(pin))
        // The pinned certificate further down the chain does not make another one trusted.
        assertThrows(PinMismatchException::class.java) { trust.checkServerTrusted(arrayOf(certificateB, certificateA), "ECDHE_ECDSA") }
    }

    @Test
    fun `for pairing any one certificate is taken, and its fingerprint is kept for the phone to pin`() {
        val trust = PinTrustManager(Trust.FirstUse)
        assertNull(trust.seen)
        trust.checkServerTrusted(arrayOf(certificateB), "ECDHE_ECDSA")
        assertArrayEquals(PairingMath.fingerprint(certificateB.encoded), trust.seen)
    }

    @Test
    fun `the bridge trusts no authority and accepts no connection`() {
        val trust = PinTrustManager(Trust.FirstUse)
        assertEquals(0, trust.acceptedIssuers.size)
        assertThrows(CertificateException::class.java) { trust.checkClientTrusted(arrayOf(certificateA), "ECDHE_ECDSA") }
    }

    // ---- the chat path ----

    private fun kotlinFiles(folder: File): List<File> = folder.walkTopDown().filter { it.isFile && it.extension == "kt" }.toList()

    private val importLine = Regex("""^\s*import\s+([\w.]+)""", RegexOption.MULTILINE)

    private fun importsOf(file: File): List<String> = importLine.findAll(file.readText()).map { it.groupValues[1] }.toList()

    @Test
    fun `no chat package imports the bridge`() {
        val chat = kotlinFiles(File(Repo.root, "app/src"))
        assertTrue("the chat app's sources were not found", chat.size > 20)
        val offenders = chat.filter { file -> importsOf(file).any { it.startsWith("app.geeg.bridge") } }.map { it.name }
        assertEquals(emptyList<String>(), offenders)
        val build = File(Repo.root, "app/build.gradle.kts").readText()
        assertTrue("the chat app's build must not depend on the bridge", "devicebridge" !in build)
    }

    @Test
    fun `the bridge imports nothing of the chat app`() {
        val bridge = kotlinFiles(File(Repo.root, "mobile/devicebridge/src/main"))
        assertTrue(bridge.size >= 5)
        val offenders = bridge.flatMap { file ->
            importsOf(file).filter { it.startsWith("app.geeg.") && !it.startsWith("app.geeg.bridge") }.map { "${file.name}: $it" }
        }
        assertEquals(emptyList<String>(), offenders)
        // It has no Android code either: it is a plain library.
        val android = bridge.flatMap { file -> importsOf(file).filter { it.startsWith("android.") || it.startsWith("androidx.") }.map { "${file.name}: $it" } }
        assertEquals(emptyList<String>(), android)
    }

    @Test
    fun `the test above does find an import when there is one`() {
        val sample = File.createTempFile("geeg-import", ".kt").apply {
            writeText("package app.geeg.ui\n\nimport app.geeg.bridge.Bridge\nimport kotlin.math.max\n")
            deleteOnExit()
        }
        assertEquals(listOf("app.geeg.bridge.Bridge", "kotlin.math.max"), importsOf(sample))
    }
}
