package app.geeg.spend

import java.time.Clock
import java.time.Instant
import java.time.ZoneId
import java.time.ZonedDateTime

/** A clock the test moves by hand. */
class MutableClock(start: ZonedDateTime) : Clock() {
    private val zoneId: ZoneId = start.zone
    var now: Instant = start.toInstant()

    override fun getZone(): ZoneId = zoneId
    override fun withZone(zone: ZoneId): Clock = MutableClock(now.atZone(zone))
    override fun instant(): Instant = now
}
