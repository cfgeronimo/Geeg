package app.geeg.local

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Finish plan step 1c, item 5: "when I'm home" is the home Wi-Fi, not any Wi-Fi. */
class HomePlaceTest {
    private var onWifi = true
    private var name: String? = "CafeGuest"
    private var saved: String? = null
    private var laptop = false
    private val place = HomePlace({ onWifi }, { name }, { saved }, { saved = it }, { laptop })

    @Test
    fun any_wifi_is_not_home() {
        assertFalse(place.atHome())
        assertEquals(null, saved)
    }

    @Test
    fun home_is_learned_where_the_laptop_answers_and_then_goes_by_the_name() {
        name = "HomeNet"; laptop = true
        assertTrue(place.atHome())
        assertEquals("HomeNet", saved)

        laptop = false // laptop asleep, still at home
        assertTrue(place.atHome())

        name = "CafeGuest"
        assertFalse(place.atHome())
        laptop = true // a look-alike address elsewhere must not move home
        assertFalse(place.atHome())
        assertEquals("HomeNet", saved)

        name = "HomeNet"; onWifi = false
        assertFalse(place.atHome())
    }

    @Test
    fun without_a_readable_name_home_is_where_the_laptop_answers_over_wifi() {
        name = null
        assertFalse(place.atHome())
        laptop = true
        assertTrue(place.atHome())
        assertEquals(null, saved)
    }
}
