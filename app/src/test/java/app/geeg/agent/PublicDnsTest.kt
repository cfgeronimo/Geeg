package app.geeg.agent

import java.net.InetAddress
import java.net.UnknownHostException
import kotlinx.coroutines.test.runTest
import okhttp3.Dns
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * A job reads the public web only: an address inside cfg's home, written out, redirected to or
 * hidden behind a name, is never fetched, so nothing of his home reaches a model service.
 */
class PublicDnsTest {

    private fun at(address: String) = InetAddress.getByName(address)

    @Test
    fun homeAndPrivateAddressesAreNotThePublicWeb() {
        listOf(
            "127.0.0.1", "10.0.0.5", "172.16.4.1", "172.31.255.254", "192.168.1.1", "192.168.1.30", "169.254.10.10", "0.0.0.0",
            // A private network such as Tailscale, and a carrier's shared range.
            "100.123.223.85", "100.64.0.1",
            "::1", "fe80::1", "fd12:3456:789a::1", "fc00::1", "224.0.0.251", "255.255.255.255",
        ).forEach { assertFalse(it, PublicDns.isPublic(at(it))) }
        listOf("8.8.8.8", "1.1.1.1", "142.250.72.14", "100.63.255.255", "100.128.0.1", "172.32.0.1", "2606:4700:4700::1111").forEach { assertTrue(it, PublicDns.isPublic(at(it))) }
    }

    @Test
    fun anAddressWrittenOutAndANameThatTurnsIntoAHomeAddressAreBothRefused() {
        val dns = PublicDns(
            object : Dns {
                override fun lookup(hostname: String) = if (hostname == "router.example.com") listOf(at("192.168.1.1")) else Dns.SYSTEM.lookup(hostname)
            },
        )
        assertThrows(UnknownHostException::class.java) { dns.lookup("192.168.1.30") }
        assertThrows(UnknownHostException::class.java) { dns.lookup("127.0.0.1") }
        assertThrows(UnknownHostException::class.java) { dns.lookup("localhost") }
        assertThrows(UnknownHostException::class.java) { dns.lookup("router.example.com") }
        // A name with one address at home and one outside keeps only the one outside.
        val mixed = PublicDns(
            object : Dns {
                override fun lookup(hostname: String) = listOf(at("10.0.0.7"), at("93.184.216.34"))
            },
        )
        assertEquals(listOf(at("93.184.216.34")), mixed.lookup("mixed.example.com"))
    }

    @Test
    fun thePageFetcherDoesNotReadAPageOnThisDeviceOrAtHome() = runTest {
        val local = MockWebServer().apply { enqueue(MockResponse().setBody("the laptop's own page")); start() }
        try {
            // By name and written out as numbers (which is never looked up, so the connection itself is checked).
            assertNull(OkPageHttp().get("http://localhost:${local.port}/pair", emptyMap()))
            assertNull(OkPageHttp().get("http://127.0.0.1:${local.port}/pair", emptyMap()))
            // Not a word of a request was sent to it.
            assertEquals(0, local.requestCount)
        } finally {
            local.shutdown()
        }
    }
}
