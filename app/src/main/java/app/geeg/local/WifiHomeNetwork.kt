package app.geeg.local

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import app.geeg.providers.HomeNetwork

/** On Wi-Fi now, by the system's connectivity service. */
class WifiHomeNetwork(context: Context) : HomeNetwork {
    private val connectivity = context.getSystemService(ConnectivityManager::class.java)
    private val wifi = context.applicationContext.getSystemService(WifiManager::class.java)

    override fun onWifi(): Boolean {
        val network = connectivity?.activeNetwork ?: return false
        val capabilities = connectivity.getNetworkCapabilities(network) ?: return false
        return capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
    }

    /** The joined Wi-Fi network's name, or null when Android won't say (no location permission, or not on Wi-Fi). */
    @Suppress("DEPRECATION")
    fun ssid(): String? = runCatching {
        wifi?.connectionInfo?.ssid?.trim('"')?.takeIf { it.isNotBlank() && it != WifiManager.UNKNOWN_SSID }
    }.getOrNull()
}

/**
 * Whether the phone is at home, for "remind me when I'm home". Being on just any Wi-Fi is not home.
 * Home is the Wi-Fi network the Geeg Laptop app was first reached on: its name is saved then, and
 * later the joined network's name must match it. While no name is saved, or Android won't give the
 * name, home means the laptop app answers over Wi-Fi right now.
 */
class HomePlace(
    private val onWifi: () -> Boolean,
    private val wifiName: () -> String?,
    private val savedName: () -> String?,
    private val saveName: (String) -> Unit,
    private val laptopOnWifi: () -> Boolean,
) {
    fun atHome(): Boolean {
        if (!onWifi()) return false
        val name = wifiName()
        val laptop = laptopOnWifi()
        var home = savedName()
        if (home == null && laptop && name != null) {
            saveName(name)
            home = name
        }
        return if (home != null && name != null) name == home else laptop
    }
}
