package app.geeg

import android.app.Application

class GeegApplication : Application() {
    val container: AppContainer by lazy { AppContainer(this) }

    override fun onCreate() {
        super.onCreate()
        // Root grants everything Geeg can hold, again on every start in case one was lost.
        Thread({ runCatching { RootGrants.grantMissing(this) } }, "geeg-root-grants").start()
    }
}
