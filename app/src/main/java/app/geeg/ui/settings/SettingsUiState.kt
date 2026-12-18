package app.geeg.ui.settings

import app.geeg.local.PhoneModel
import app.geeg.providers.Provider
import app.geeg.settings.Defaults
import app.geeg.settings.ProviderSettings
import app.geeg.spend.Pricing
import app.geeg.spend.Usd

/** What the Settings screen shows: one card per provider. It never holds an API key. */
data class SettingsUiState(
    val cards: List<ProviderCard> = Provider.entries.filter { it.needsKey }.map { ProviderCard(it) },
    val phone: PhoneModelState = PhoneModelState(),
    /** The "Phone tools" switch (`app.geeg.tools`). Off by default. */
    val phoneTools: Boolean = false,
    /** "Smart conversation" (`app.geeg.mind`): persona and memory context. Off by default. */
    val smartConversation: Boolean = false,
    /** "Projects and memory" (`app.geeg.mind`). Off by default. */
    val projectsMemory: Boolean = false,
    /** "Laptop hand-off" (`app.geeg.laptop`). Off by default. */
    val laptopHandoff: Boolean = false,
    /** The Geeg Laptop app this phone is linked to; null when not linked. The token is never in the state. */
    /** "Share memory with the laptop" (`app.geeg.mind.MemorySync`). Off by default. */
    val memorySync: Boolean = false,
    val testAgent: Boolean = false,
    /** "Conductor" (`app.geeg.dot`): the thread with Geegee as the home screen. Off by default in Geeg. */
    val conductor: Boolean = false,
    /** With the conductor on: start a call as soon as the app opens. */
    val listenOnOpen: Boolean = false,
    val laptopUrl: String? = null,
    /** How the phone reaches the laptop app now. */
    val laptopState: app.geeg.laptop.LinkState = app.geeg.laptop.LinkState.OFF,
)

/** The model on the phone: which one Geeg uses, and which files are there. */
data class PhoneModelState(
    val selected: PhoneModel = PhoneModel.DEFAULT,
    val present: Set<PhoneModel> = emptySet(),
    val folder: String = "",
)

enum class KeyStatus { CHECKING, SAVED, NONE }

/** The fields of a card that are checked before they are saved. */
enum class Field { MODEL_ID, INPUT_PRICE, OUTPUT_PRICE, DAILY_CAP }

data class ProviderCard(
    val provider: Provider,
    val keyStatus: KeyStatus = KeyStatus.CHECKING,
    val keySaveFailed: Boolean = false,
    val saved: ProviderSettings = Defaults.of(provider),
    val form: ProviderForm = ProviderForm.of(saved),
    val invalid: Set<Field> = emptySet(),
    val spentTodayMicros: Long = 0,
) {
    val hasUnsavedChanges: Boolean get() = form != ProviderForm.of(saved)

    /** A saved daily cap of 0 means the provider is never called. */
    val blocked: Boolean get() = saved.dailyCapMicros == 0L
}

/** The text in a card's model, price and cap fields, as typed. */
data class ProviderForm(
    val modelId: String,
    val inputPrice: String,
    val outputPrice: String,
    val dailyCap: String,
) {
    fun with(field: Field, text: String): ProviderForm = when (field) {
        Field.MODEL_ID -> copy(modelId = text)
        Field.INPUT_PRICE -> copy(inputPrice = text)
        Field.OUTPUT_PRICE -> copy(outputPrice = text)
        Field.DAILY_CAP -> copy(dailyCap = text)
    }

    /** Blank, negative or otherwise unreadable amounts are invalid; 0 is a valid amount. */
    fun invalidFields(): Set<Field> = buildSet {
        if (modelId.isBlank()) add(Field.MODEL_ID)
        if (Usd.parseMicros(inputPrice) == null) add(Field.INPUT_PRICE)
        if (Usd.parseMicros(outputPrice) == null) add(Field.OUTPUT_PRICE)
        if (Usd.parseMicros(dailyCap) == null) add(Field.DAILY_CAP)
    }

    /** The settings this form describes, or null while a field is invalid. */
    fun toSettings(): ProviderSettings? {
        if (modelId.isBlank()) return null
        val input = Usd.parseMicros(inputPrice) ?: return null
        val output = Usd.parseMicros(outputPrice) ?: return null
        val cap = Usd.parseMicros(dailyCap) ?: return null
        return ProviderSettings(modelId.trim(), Pricing(input, output), cap)
    }

    companion object {
        fun of(settings: ProviderSettings) = ProviderForm(
            modelId = settings.modelId,
            inputPrice = Usd.format(settings.pricing.inputMicrosPerMillion),
            outputPrice = Usd.format(settings.pricing.outputMicrosPerMillion),
            dailyCap = Usd.format(settings.dailyCapMicros),
        )
    }
}
