package app.geeg

import org.junit.Assert.assertEquals
import org.junit.Test

class AppInfoTest {
    @Test
    fun appNameIsGeeg() {
        assertEquals("Geeg", AppInfo.NAME)
    }
}
