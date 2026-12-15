package app.geeg

import android.app.Application
import kotlinx.coroutines.runBlocking

class GeegApplication : Application() {
    val container: AppContainer by lazy { AppContainer(this) }

    override fun onCreate() {
        super.onCreate()
        // Root grants what Geeg can hold, again on every start in case one was lost. Notification
        // and screen access follow the "Phone tools" switch (decision D1).
        Thread({
            runCatching {
                val phoneTools = runBlocking { container.assistSettings.get().phoneTools }
                RootGrants.apply(this, phoneTools)
            }
        }, "geeg-root-grants").start()
    }
}
