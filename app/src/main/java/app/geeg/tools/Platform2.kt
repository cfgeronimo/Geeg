package app.geeg.tools

/** What the wave 2 tools need from Android and the network, as interfaces for JVM tests. */

/** Plain HTTP GET; returns the body or null. Only used for search, weather and geocoding. */
fun interface Http {
    suspend fun get(url: String): String?
}

interface MusicApp {
    /** Asks Spotify to find and play [query]. False when Spotify isn't installed. */
    fun playFromSearch(query: String): Boolean
}

data class Place(val name: String, val lat: Double, val lon: Double)

interface Location {
    /** The phone's last known place, or null without permission or a fix. */
    fun lastKnown(): Place?
}

data class Event(val title: String, val startMillis: Long, val endMillis: Long, val allDay: Boolean, val location: String?)

interface Calendar {
    fun between(fromMillis: Long, toMillis: Long): List<Event>
    /** Adds an event; returns false without permission. */
    fun add(title: String, startMillis: Long, endMillis: Long): Boolean
}

data class Contact(val name: String, val number: String)

interface Phone {
    fun contacts(): List<Contact>
    fun call(number: String): Boolean
    fun text(number: String, message: String): Boolean
}

data class Note(val id: Long, val text: String, val savedAt: Long)

interface NotesStore {
    fun add(text: String, at: Long): Long
    fun search(query: String, limit: Int = 5): List<Note>
    fun recent(limit: Int = 5): List<Note>
    fun delete(id: Long): Boolean
}

data class PhoneNotification(val app: String, val title: String, val text: String, val key: String, val canReply: Boolean)

interface Notifications {
    /** Newest first. Empty when the listener isn't enabled. */
    fun current(): List<PhoneNotification>
    fun reply(key: String, message: String): Boolean
    fun dismissAll(): Boolean
}
