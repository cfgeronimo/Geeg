package app.geeg.laptop

import java.io.File
import java.net.URI
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Android blocks plain HTTP to any host the network security config doesn't name, without an
 * error the app can show (on the N30 the USB route stayed "Reconnecting" while 127.0.0.1:8770
 * answered from the shell). Every laptop route must be allowed there.
 */
class LaptopRoutesAllowedTest {
    private val config = File("src/main/res/xml/network_security_config.xml").readText()

    private fun allowed(url: String): Boolean {
        val host = URI(url).host
        return Regex("<domain[^>]*>\\s*${Regex.escape(host)}\\s*</domain>").containsMatchIn(config)
    }

    @Test
    fun theWifiRouteMayUsePlainHttp() {
        assertTrue(allowed(LaptopLink.DEFAULT_URL))
    }

    @Test
    fun theUsbRouteMayUsePlainHttp() {
        assertTrue(allowed(Handoff.USB_URL))
    }
}
