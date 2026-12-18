package app.geeg

/**
 * Geegee (cfg, Dec 18): the same code built as its own app (package app.geegee) that opens on the
 * conductor screen, like a personal agent you talk to: it answers on the phone, hands real work to
 * the Geeg Laptop app and reports back (`app.geeg.dot`, docs/COMMANDS.md section 21). [ON] is true
 * only in the "geegee" build type; in Geeg itself the conductor is a Settings switch, off by default.
 */
object Geegee {
    const val ON: Boolean = BuildConfig.GEEGEE
    const val NAME = "Geegee"
}
