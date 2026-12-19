package app.geeg.agent

import java.net.Inet4Address
import java.net.Inet6Address
import java.net.InetAddress
import java.net.UnknownHostException
import okhttp3.Dns
import okhttp3.Interceptor
import okhttp3.Response

/**
 * The web for a job is the public web only. A page that a search turned up, or one that a page
 * redirects to, may point at an address inside cfg's home: the router's page, the laptop's Geeg
 * app, this phone itself. What is there is his, and reading it would hand it to a model service.
 * Every name a page fetch looks up goes through here, so a name that turns into a home address is
 * refused before anything connects. An address written out as numbers is never looked up at all,
 * so [PublicOnly] checks where each connection really goes as well.
 */
class PublicDns(private val system: Dns = Dns.SYSTEM) : Dns {

    override fun lookup(hostname: String): List<InetAddress> {
        val found = system.lookup(hostname).filter(::isPublic)
        if (found.isEmpty()) throw UnknownHostException("$hostname is not on the public web")
        return found
    }

    companion object {
        fun isPublic(address: InetAddress): Boolean {
            if (address.isAnyLocalAddress || address.isLoopbackAddress || address.isLinkLocalAddress || address.isSiteLocalAddress || address.isMulticastAddress) return false
            val b = address.address.map { it.toInt() and 0xff }
            return when (address) {
                is Inet4Address -> when {
                    b[0] == 0 -> false
                    // Shared address space: carrier NAT, and private networks such as Tailscale.
                    b[0] == 100 && b[1] in 64..127 -> false
                    b[0] == 192 && b[1] == 0 && b[2] == 0 -> false
                    b[0] == 198 && b[1] in 18..19 -> false
                    b[0] >= 240 -> false
                    else -> true
                }
                // Unique local addresses (fc00::/7): a home network's own IPv6 range.
                is Inet6Address -> (b[0] and 0xfe) != 0xfc
                else -> false
            }
        }
    }
}

/**
 * Stops a page fetch whose connection goes anywhere but the public web, whatever the address looked
 * like: written out as numbers ("http://192.168.1.1/"), reached by a redirect, or behind a name.
 * It runs for every hop, after the connection is made and before a word of the request is sent.
 */
object PublicOnly : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val address = chain.connection()?.socket()?.inetAddress
        if (address == null || !PublicDns.isPublic(address)) throw java.io.IOException("${chain.request().url.host} is not on the public web")
        return chain.proceed(chain.request())
    }
}
