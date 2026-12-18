package app.geeg.assist

import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map

/**
 * On/off switches for the voice and search helpers in this package. All off by default, per the
 * roadmap rule. Remove the feature by deleting `app.geeg.assist` and its tests.
 */
data class AssistSettings(
    /** Speak at most a few short sentences; full text and sources stay on screen. */
    val shortSpokenReplies: Boolean = false,
    /** Answer from the model unless the question needs fresh facts (see [SearchGate]). */
    val searchOnlyWhenNeeded: Boolean = false,
    /** Reuse a recent answer to the same question instead of fetching again (see [AnswerCache]). */
    val answerCache: Boolean = false,
    /** Name, tone and follow-up habits from [ConversationStyle]. */
    val conversationStyle: Boolean = false,
    /** Keep task outcomes and corrections, and offer learned shortcuts ([LearningLog]). */
    val learnFromOutcomes: Boolean = false,
    /** "queue up …" and "make a playlist …" from the taste memory (`app.geeg.playlist`). */
    val musicQueueAndPlaylists: Boolean = false,
    /** Phone-or-laptop placement for whole tasks ([TaskPlacement]). */
    val taskRouting: Boolean = false,
    /** The phone tools (`app.geeg.tools`): timers, apps, device controls and the rest. */
    val phoneTools: Boolean = false,
    /** Geeg's personality and conversation rules plus a short memory context (`app.geeg.mind`). */
    val smartConversation: Boolean = false,
    /** Projects, tasks, decisions and "where were we", answered from the phone's own store. */
    val projectsMemory: Boolean = false,
    /** Hands harder chat work to the Geeg Laptop app (phone first for quick work; no paid models). */
    val laptopHandoff: Boolean = false,
    /** Keeps a read copy of Geeg's memory on the Geeg Laptop app (needs Laptop hand-off). */
    val memorySync: Boolean = false,
    /** The laptop's testing agent on its own screen, reached over the hand-off link (app.geeg.testagent). */
    val testAgent: Boolean = false,
    /** The conductor screen and its rules: work goes to the laptop, check-ins, results (app.geeg.dot). */
    val conductor: Boolean = false,
    /** With the conductor on: start listening as soon as the app opens. */
    val listenOnOpen: Boolean = false,
    /**
     * The phone agent (app.geeg.agent): apps, music and videos from ordinary speech, and larger jobs
     * (research, a task across apps) run on the phone itself with its tools.
     */
    val agent: Boolean = false,
    /**
     * The agent's larger jobs may ask model services on the internet (app.geeg.agent.CloudBrain). The name is from
     * when all of them were free; a paid one is only ever asked when cfg picked it.
     * Off unless cfg switches it on (house rule 6); nothing personal is sent (house rule 3).
     */
    val freeBrain: Boolean = false,
) {
    companion object {
        /**
         * Where the Geegee build starts (app.geeg.Geegee): the conductor and what it leans on are on
         * from the first start, so it works without a trip through Settings. It stands on its own
         * (cfg, Dec 18): Laptop hand-off is off until cfg switches it on. Memory sync stays off too:
         * the Geeg app on the N30 is the memory master, and a second app must not sync a second copy.
         * The agent and its free brain are on (cfg, Dec 18); in Geeg both stay off until cfg switches them on.
         */
        val GEEGEE = AssistSettings(
            phoneTools = true,
            smartConversation = true,
            projectsMemory = true,
            conductor = true,
            listenOnOpen = true,
            agent = true,
            // cfg, Dec 18 (his answer on the question card): "On, works today", the no-account service included.
            freeBrain = true,
        )
    }
}

class AssistSettingsStore(
    private val dataStore: DataStore<Preferences>,
    /** What a switch is before cfg has ever touched it. */
    private val defaults: AssistSettings = AssistSettings(),
) {

    val settings: Flow<AssistSettings> = dataStore.data.map { prefs ->
        AssistSettings(
            shortSpokenReplies = prefs[SHORT_SPOKEN] ?: defaults.shortSpokenReplies,
            searchOnlyWhenNeeded = prefs[SEARCH_GATE] ?: defaults.searchOnlyWhenNeeded,
            answerCache = prefs[CACHE] ?: defaults.answerCache,
            conversationStyle = prefs[STYLE] ?: defaults.conversationStyle,
            learnFromOutcomes = prefs[LEARN] ?: defaults.learnFromOutcomes,
            musicQueueAndPlaylists = prefs[MUSIC] ?: defaults.musicQueueAndPlaylists,
            taskRouting = prefs[ROUTING] ?: defaults.taskRouting,
            phoneTools = prefs[TOOLS] ?: defaults.phoneTools,
            smartConversation = prefs[SMART] ?: defaults.smartConversation,
            projectsMemory = prefs[PROJECTS] ?: defaults.projectsMemory,
            laptopHandoff = prefs[HANDOFF] ?: defaults.laptopHandoff,
            memorySync = prefs[MEMORY_SYNC] ?: defaults.memorySync,
            testAgent = prefs[TEST_AGENT] ?: defaults.testAgent,
            conductor = prefs[CONDUCTOR] ?: defaults.conductor,
            listenOnOpen = prefs[LISTEN_ON_OPEN] ?: defaults.listenOnOpen,
            agent = prefs[AGENT] ?: defaults.agent,
            freeBrain = prefs[FREE_BRAIN] ?: defaults.freeBrain,
        )
    }

    suspend fun get(): AssistSettings = settings.first()

    suspend fun set(value: AssistSettings) {
        dataStore.edit {
            it[SHORT_SPOKEN] = value.shortSpokenReplies
            it[SEARCH_GATE] = value.searchOnlyWhenNeeded
            it[CACHE] = value.answerCache
            it[STYLE] = value.conversationStyle
            it[LEARN] = value.learnFromOutcomes
            it[MUSIC] = value.musicQueueAndPlaylists
            it[ROUTING] = value.taskRouting
            it[TOOLS] = value.phoneTools
            it[SMART] = value.smartConversation
            it[PROJECTS] = value.projectsMemory
            it[HANDOFF] = value.laptopHandoff
            it[MEMORY_SYNC] = value.memorySync
            it[TEST_AGENT] = value.testAgent
            it[CONDUCTOR] = value.conductor
            it[LISTEN_ON_OPEN] = value.listenOnOpen
            it[AGENT] = value.agent
            it[FREE_BRAIN] = value.freeBrain
        }
    }

    private companion object {
        val SHORT_SPOKEN = booleanPreferencesKey("assist_short_spoken_replies")
        val SEARCH_GATE = booleanPreferencesKey("assist_search_only_when_needed")
        val CACHE = booleanPreferencesKey("assist_answer_cache")
        val STYLE = booleanPreferencesKey("assist_conversation_style")
        val LEARN = booleanPreferencesKey("assist_learn_from_outcomes")
        val MUSIC = booleanPreferencesKey("assist_music_queue_and_playlists")
        val ROUTING = booleanPreferencesKey("assist_task_routing")
        val TOOLS = booleanPreferencesKey("assist_phone_tools")
        val SMART = booleanPreferencesKey("assist_smart_conversation")
        val PROJECTS = booleanPreferencesKey("assist_projects_memory")
        val HANDOFF = booleanPreferencesKey("assist_laptop_handoff")
        val MEMORY_SYNC = booleanPreferencesKey("assist_memory_sync")
        val TEST_AGENT = booleanPreferencesKey("assist_test_agent")
        val CONDUCTOR = booleanPreferencesKey("assist_conductor")
        val LISTEN_ON_OPEN = booleanPreferencesKey("assist_listen_on_open")
        val AGENT = booleanPreferencesKey("assist_agent")
        val FREE_BRAIN = booleanPreferencesKey("assist_free_brain")
    }
}
