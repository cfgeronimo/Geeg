package app.geeg

import android.app.Application
import kotlinx.coroutines.runBlocking

class GeegApplication : Application() {
    val container: AppContainer by lazy { AppContainer(this) }

    override fun onCreate() {
        super.onCreate()
        // Root grants what the switched-on features use, again on every start (cfg's D1 pick).
        Thread({
            runCatching {
                val toolsOn = runBlocking { container.assistSettings.get().phoneTools }
                RootGrants.apply(this, toolsOn)
            }
        }, "geeg-root-grants").start()
    }
}
