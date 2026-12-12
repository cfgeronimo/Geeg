package app.geeg.keys

/** A provider API key. Read [value] only to build the auth header for that provider. */
class ApiKey(val value: String) {

    init {
        require(value.isNotBlank()) { "API key is blank" }
    }

    override fun equals(other: Any?): Boolean = other is ApiKey && other.value == value

    override fun hashCode(): Int = value.hashCode()

    override fun toString(): String = "ApiKey(redacted)"
}
