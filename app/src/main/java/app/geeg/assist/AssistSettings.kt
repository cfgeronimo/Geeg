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
)

class AssistSettingsStore(private val dataStore: DataStore<Preferences>) {

    val settings: Flow<AssistSettings> = dataStore.data.map { prefs ->
        AssistSettings(
            shortSpokenReplies = prefs[SHORT_SPOKEN] ?: false,
            searchOnlyWhenNeeded = prefs[SEARCH_GATE] ?: false,
            answerCache = prefs[CACHE] ?: false,
            conversationStyle = prefs[STYLE] ?: false,
            learnFromOutcomes = prefs[LEARN] ?: false,
            musicQueueAndPlaylists = prefs[MUSIC] ?: false,
            taskRouting = prefs[ROUTING] ?: false,
            phoneTools = prefs[TOOLS] ?: false,
            smartConversation = prefs[SMART] ?: false,
            projectsMemory = prefs[PROJECTS] ?: false,
            laptopHandoff = prefs[HANDOFF] ?: false,
            memorySync = prefs[MEMORY_SYNC] ?: false,
            testAgent = prefs[TEST_AGENT] ?: false,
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
    }
}
