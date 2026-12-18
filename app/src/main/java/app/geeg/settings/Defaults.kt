package app.geeg.settings

import app.geeg.providers.Provider
import app.geeg.spend.Pricing
import app.geeg.spend.Usd

/**
 * Starting values for the settings the owner can change in the app. Prices are USD per million
 * tokens, written here in micro-dollars (4.00 USD = 4_000_000).
 *
 * All values were taken on 2026-12-12.
 *
 * Claude: model claude-opus-5-5, 4.00 in / 20.00 out. Given by the owner; not looked up.
 *
 * ChatGPT: model gpt-6.2-sol, 2.00 in / 10.00 out (standard tier, uncached input).
 *   Source: https://developers.openai.com/api/docs/models and
 *   https://developers.openai.com/api/docs/pricing, read 2026-12-12.
 *   The models page describes it as the "go-to model for everyday work"; gpt-6.3-astra
 *   (8.00 / 40.00) is the one for the hardest projects and was not chosen for quick answers.
 *
 * DeepSeek: model deepseek-flash, 0.30 in / 1.20 out.
 *   Source: https://api-docs.deepseek.com/quick_start/pricing, read 2026-12-12.
 *   DeepSeek bills half of this off-peak (0.15 / 0.60) and far less for cached input. The app
 *   keeps one price per direction, so it uses the peak, cache-miss price and may count a little
 *   more than the real bill, never less.
 */
object Defaults {
    /** 1.00 USD a day for each provider. */
    const val DAILY_CAP_MICROS = Usd.MICROS_PER_DOLLAR

    /**
     * The phone model a fresh install starts on. Geeg keeps the one it has always started on. Geegee
     * starts on [app.geeg.local.PhoneModel.DEFAULT] (the one measured fastest on the N30, and the
     * file tools/geegee-install.ps1 copies), so it can answer the first time it is opened.
     */
    fun phoneModelId(geegee: Boolean = app.geeg.Geegee.ON): String =
        if (geegee) app.geeg.local.PhoneModel.DEFAULT.id else "qwen3.5-4b-abliterated"

    fun of(provider: Provider): ProviderSettings = when (provider) {
        Provider.CLAUDE -> ProviderSettings(
            modelId = "claude-opus-5-5",
            pricing = Pricing(inputMicrosPerMillion = 4_000_000, outputMicrosPerMillion = 20_000_000),
            dailyCapMicros = DAILY_CAP_MICROS,
        )
        Provider.CHATGPT -> ProviderSettings(
            modelId = "gpt-6.2-sol",
            pricing = Pricing(inputMicrosPerMillion = 2_000_000, outputMicrosPerMillion = 10_000_000),
            dailyCapMicros = DAILY_CAP_MICROS,
        )
        Provider.DEEPSEEK -> ProviderSettings(
            modelId = "deepseek-flash",
            pricing = Pricing(inputMicrosPerMillion = 300_000, outputMicrosPerMillion = 1_200_000),
            dailyCapMicros = DAILY_CAP_MICROS,
        )
        // Local models cost nothing per token. The model id picks the file (see PhoneModel).
        Provider.ON_PHONE -> ProviderSettings(
            modelId = phoneModelId(),
            pricing = Pricing(inputMicrosPerMillion = 0, outputMicrosPerMillion = 0),
            dailyCapMicros = DAILY_CAP_MICROS,
        )
        // The laptop's llama-server serves one model at a time; the id is shown in captions.
        Provider.LAPTOP -> ProviderSettings(
            modelId = "qwen3.8-27b-abliterated",
            pricing = Pricing(inputMicrosPerMillion = 0, outputMicrosPerMillion = 0),
            dailyCapMicros = DAILY_CAP_MICROS,
        )
    }

    /** The Geeg hub on the laptop, on the home Wi-Fi only (laptop/geeg-hub). */
    const val LAPTOP_HUB_URL = "http://192.168.1.7:8765"
}
