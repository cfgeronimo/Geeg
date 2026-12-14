package app.geeg.local

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import app.geeg.providers.HomeNetwork

/** On Wi-Fi now, by the system's connectivity service. */
class WifiHomeNetwork(context: Context) : HomeNetwork {
    private val connectivity = context.getSystemService(ConnectivityManager::class.java)

    override fun onWifi(): Boolean {
        val network = connectivity?.activeNetwork ?: return false
        val capabilities = connectivity.getNetworkCapabilities(network) ?: return false
        return capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
    }
}
