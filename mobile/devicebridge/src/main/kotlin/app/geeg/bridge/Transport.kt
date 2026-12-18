package app.geeg.bridge

import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager
import okhttp3.ConnectionSpec
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.TlsVersion
import okhttp3.WebSocket
import okhttp3.WebSocketListener

/** Which certificate a connection may accept. */
sealed interface Trust {
    /** Exactly the certificate with this fingerprint. Every connection after pairing. */
    data class Pinned(val fingerprint: ByteArray) : Trust {
        override fun equals(other: Any?): Boolean = other is Pinned && fingerprint.contentEquals(other.fingerprint)

        override fun hashCode(): Int = fingerprint.contentHashCode()
    }

    /**
     * Any certificate, for the one exchange of pairing: the phone does not know the laptop's
     * certificate yet. What makes this safe is the code and the six digits, not the connection.
     */
    data object FirstUse : Trust
}

/** One open connection to the laptop. */
interface Wire {
    fun send(text: String)

    fun close()
}

/** What a connection tells the bridge. Calls come one at a time. */
interface WireListener {
    /** The connection is open. [fingerprint] is of the certificate the laptop showed on it. */
    fun onOpen(fingerprint: ByteArray)

    fun onText(text: String)

    /** The connection is over, for any reason. [pinMismatch] when the certificate was not the pinned one. */
    fun onClosed(pinMismatch: Boolean)
}

/** Opens connections to a laptop. Tests put a laptop of their own behind this. */
fun interface Connector {
    fun open(host: String, port: Int, trust: Trust, listener: WireListener): Wire
}

/** The certificate was not the one this phone pinned at pairing. */
class PinMismatchException : CertificateException("The laptop's certificate does not match the one this phone paired with.")

/**
 * Trusts one certificate by its fingerprint, or, for pairing, any one certificate, and remembers
 * the fingerprint of the one it saw. It never asks the system's list of authorities: the
 * laptop's certificate is self-signed, and no authority vouches for it.
 */
class PinTrustManager(private val trust: Trust) : X509TrustManager {
    /** The fingerprint of the certificate the laptop showed. */
    @Volatile
    var seen: ByteArray? = null
        private set

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        val certificate = chain?.firstOrNull() ?: throw CertificateException("The laptop showed no certificate.")
        val fingerprint = PairingMath.fingerprint(certificate.encoded)
        if (trust is Trust.Pinned && !fingerprint.contentEquals(trust.fingerprint)) throw PinMismatchException()
        seen = fingerprint
    }

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        throw CertificateException("The bridge accepts no connections.")
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

/**
 * The bridge's own HTTP client: OkHttp over TLS 1.3, trusting one pinned certificate. It is
 * built here and used nowhere else; the chat app's provider clients keep the system's trust
 * store and are not touched (docs/adr/0008, "Consequences").
 */
class OkHttpConnector : Connector {
    override fun open(host: String, port: Int, trust: Trust, listener: WireListener): Wire {
        val trustManager = PinTrustManager(trust)
        val context = SSLContext.getInstance("TLSv1.3")
        context.init(null, arrayOf(trustManager), null)
        val client = OkHttpClient.Builder()
            .sslSocketFactory(context.socketFactory, trustManager)
            // The laptop is reached by address, and its certificate names no address. Trust
            // comes from the pin alone.
            .hostnameVerifier { _, _ -> true }
            .connectionSpecs(listOf(ConnectionSpec.Builder(ConnectionSpec.RESTRICTED_TLS).tlsVersions(TlsVersion.TLS_1_3).build()))
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.SECONDS)
            // A connection that died without a word is noticed: the laptop answers each ping.
            .pingInterval(15, TimeUnit.SECONDS)
            .build()
        val request = Request.Builder().url("https://$host:$port/v1/session").build()
        val closed = java.util.concurrent.atomic.AtomicBoolean(false)
        fun end(pinMismatch: Boolean) {
            if (closed.compareAndSet(false, true)) {
                listener.onClosed(pinMismatch)
                // Nothing else uses this client. Its threads are let go with the connection.
                client.dispatcher.executorService.shutdown()
                client.connectionPool.evictAll()
            }
        }
        val socket = client.newWebSocket(
            request,
            object : WebSocketListener() {
                override fun onOpen(webSocket: WebSocket, response: Response) {
                    listener.onOpen(trustManager.seen ?: ByteArray(0))
                }

                override fun onMessage(webSocket: WebSocket, text: String) = listener.onText(text)

                override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                    webSocket.close(1000, null)
                    end(false)
                }

                override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = end(false)

                override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                    end(generateSequence(t) { it.cause }.any { it is PinMismatchException })
                }
            },
        )
        return object : Wire {
            override fun send(text: String) {
                socket.send(text)
            }

            override fun close() {
                socket.close(1000, null)
                end(false)
            }
        }
    }
}
