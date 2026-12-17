package app.geeg.local

import org.junit.Assert.assertEquals
import org.junit.Test

class FastCoreThreadsTest {
    @Test
    fun oneplusN30UsesItsTwoFastCores() {
        assertEquals(2, fastCoreThreads(List(6) { 439 } + listOf(1024, 1024)))
    }

    @Test
    fun fourFastCoresUseFour() {
        assertEquals(4, fastCoreThreads(List(4) { 400 } + List(4) { 1024 }))
    }

    @Test
    fun oneFastestCoreStillGetsTwoThreads() {
        assertEquals(2, fastCoreThreads(List(4) { 300 } + List(3) { 700 } + listOf(1024)))
    }

    @Test
    fun manyEqualCoresAreCappedAtFour() {
        assertEquals(4, fastCoreThreads(List(8) { 1024 }))
    }

    @Test
    fun unknownCapacitiesGiveTwo() {
        assertEquals(2, fastCoreThreads(emptyList()))
        assertEquals(2, fastCoreThreads(listOf(0, 0)))
    }
}
