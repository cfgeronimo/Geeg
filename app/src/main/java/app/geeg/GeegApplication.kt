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
    val container: AppContainer by lazy {
        if (Farm.ON) AppContainer(this).also { Farm.seed(this, it.memory) }.also { it.watchLaptopHandoff() }
        else AppContainer(this).also(::startRootGrants).also { it.watchLaptopHandoff() }
    }

    override fun onCreate() {
        super.onCreate()
        // The test-farm build never runs on the live phone.
        if (Farm.ON && Farm.isLivePhone(android.os.Build.MODEL)) {
            android.util.Log.e("Geeg", "The test-farm build does not run on the N30")
            android.os.Process.killProcess(android.os.Process.myPid())
        }
    }

    private fun startRootGrants(container: AppContainer) {
        Thread({
            runCatching {
                val phoneTools = runBlocking { container.assistSettings.get().phoneTools }
                RootGrants.apply(this, phoneTools)
            }
        }, "geeg-root-grants").start()
    }
}
