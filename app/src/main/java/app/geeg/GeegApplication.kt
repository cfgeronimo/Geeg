package app.geeg

import android.app.Application

class GeegApplication : Application() {
    val container: AppContainer by lazy { AppContainer(this) }
}
