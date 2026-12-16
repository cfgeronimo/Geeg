package app.geeg

import android.app.Application
import kotlinx.coroutines.runBlocking

class GeegApplication : Application() {
    /**
     * Built the first time anything in Geeg needs it (the screen, a service). Building it also
     * starts root grants, again on every start in case one was lost; notification and screen
     * access follow the "Phone tools" switch (decision D1). onCreate does not touch the container,
     * so a test that builds its own AppContainer never has two DataStores on the same files.
     */
    val container: AppContainer by lazy { AppContainer(this).also(::startRootGrants).also { it.watchLaptopHandoff() } }

    private fun startRootGrants(container: AppContainer) {
        Thread({
            runCatching {
                val phoneTools = runBlocking { container.assistSettings.get().phoneTools }
                RootGrants.apply(this, phoneTools)
            }
        }, "geeg-root-grants").start()
    }
}
