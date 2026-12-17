package app.geeg.assist

import app.geeg.assist.TaskPlacement.Context
import app.geeg.assist.TaskPlacement.Job
import app.geeg.assist.TaskPlacement.Where
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TaskPlacementTest {
    private val home = Context(laptopReachable = true, onHomeWifi = true, phoneOnly = false)
    private val away = Context(laptopReachable = false, onHomeWifi = false, phoneOnly = false)
    private val homeLaptopOff = Context(laptopReachable = false, onHomeWifi = true, phoneOnly = false)

    @Test fun readsTheKindOfJob() {
        assertEquals(Job.CODE_OR_BUILD, TaskPlacement.classify("build me an app that tracks water"))
        assertEquals(Job.OPEN_APP, TaskPlacement.classify("open Spotify"))
        assertEquals(Job.PHONE_CONTROL, TaskPlacement.classify("turn the brightness down"))
        assertEquals(Job.LONG_RESEARCH, TaskPlacement.classify("research the best e-bikes"))
        assertEquals(Job.MEDIA_SERVER, TaskPlacement.classify("is jellyfin up"))
        assertEquals(Job.SMALL_SCRIPT, TaskPlacement.classify("write a script to rename my files"))
        assertEquals(Job.QUICK_ANSWER, TaskPlacement.classify("how tall is Everest"))
        assertEquals(Job.OFFLINE, TaskPlacement.classify("how tall is Everest", offline = true))
    }

    @Test fun phoneOnlyByDefaultEvenWithTheLaptopUp() {
        val ctx = Context(laptopReachable = true, onHomeWifi = true)
        val memory = RoutingMemory().apply { corrected(Job.QUICK_ANSWER, Where.LAPTOP) }
        for (job in Job.entries) {
            val where = TaskPlacement.place(job, ctx, memory).where
            assertEquals(job.name, if (job.heavy) Where.PHONE_LIGHT else Where.PHONE, where)
        }
    }

    @Test fun lightJobsStayOnThePhoneHeavyGoToTheLaptop() {
        assertEquals(Where.PHONE, TaskPlacement.place(Job.QUICK_ANSWER, home).where)
        assertEquals(Where.PHONE, TaskPlacement.place(Job.OPEN_APP, home).where)
        assertEquals(Where.LAPTOP, TaskPlacement.place(Job.CODE_OR_BUILD, home).where)
        assertEquals(Where.LAPTOP, TaskPlacement.place(Job.BIG_THINKING, home).where)
    }

    @Test fun laptopOffQueuesBuildsAndLightensThinking() {
        val build = TaskPlacement.place(Job.CODE_OR_BUILD, homeLaptopOff)
        assertEquals(Where.QUEUE_FOR_LAPTOP, build.where)
        assertTrue(build.tryWakeOnLan)
        assertEquals(false, TaskPlacement.place(Job.CODE_OR_BUILD, away).tryWakeOnLan)
        assertEquals(Where.PHONE_LIGHT, TaskPlacement.place(Job.LONG_RESEARCH, away).where)
    }

    @Test fun lowBatterySendsScriptsToTheLaptopWhenItCan() {
        val low = home.copy(batteryPercent = 12)
        assertEquals(Where.LAPTOP, TaskPlacement.place(Job.SMALL_SCRIPT, low).where)
        assertEquals(Where.PHONE, TaskPlacement.place(Job.SMALL_SCRIPT, low.copy(charging = true)).where)
        assertEquals(Where.PHONE, TaskPlacement.place(Job.PHONE_CONTROL, low).where)
    }

    @Test fun learnsFromCorrectionsAndFailures() {
        val memory = RoutingMemory()
        memory.corrected(Job.QUICK_ANSWER, Where.LAPTOP)
        assertEquals(Where.LAPTOP, TaskPlacement.place(Job.QUICK_ANSWER, home, memory).where)
        memory.failedOn(Job.LONG_RESEARCH, Where.LAPTOP)
        assertEquals(Where.LAPTOP, TaskPlacement.place(Job.LONG_RESEARCH, home, memory).where)
        memory.failedOn(Job.LONG_RESEARCH, Where.LAPTOP)
        assertEquals(Where.PHONE, TaskPlacement.place(Job.LONG_RESEARCH, home, memory).where)
        memory.clear()
        assertEquals(Where.PHONE, TaskPlacement.place(Job.QUICK_ANSWER, home, memory).where)
    }

    @Test fun queueRunsSafeTasksAsksAgainForRiskyAndDropsOldOnes() {
        var t = 0L
        val q = LaptopQueue(now = { t })
        q.add("build the water app", Job.CODE_OR_BUILD)
        q.add("Build the water app!", Job.CODE_OR_BUILD)
        assertEquals(1, q.size)
        t += LaptopQueue.MAX_AGE + 1
        q.add("delete the old builds", Job.CODE_OR_BUILD)
        q.add("research e-bikes", Job.LONG_RESEARCH)
        val d = q.drain()
        assertEquals(listOf("research e-bikes"), d.run.map { it.request })
        assertEquals(listOf("delete the old builds"), d.askFirst.map { it.request })
        assertEquals(listOf("build the water app"), d.expired.map { it.request })
        assertEquals(0, q.size)
    }
}
