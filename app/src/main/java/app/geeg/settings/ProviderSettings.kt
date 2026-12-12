package app.geeg.settings

import app.geeg.spend.Pricing

/** The non-secret settings of one provider. The daily cap is in micro-dollars; 0 blocks the provider. */
data class ProviderSettings(
    val modelId: String,
    val pricing: Pricing,
    val dailyCapMicros: Long,
) {
    init {
        require(modelId.isNotBlank()) { "model id must not be blank" }
        require(dailyCapMicros >= 0) { "daily cap must not be negative" }
    }
}
