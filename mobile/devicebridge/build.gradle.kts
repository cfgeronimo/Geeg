// The device bridge: the N30's side of docs/PROTOCOL.md, as a plain Kotlin library for the JVM
// (docs/adr/0011, "Amended at Gate 3"). It has no Android code, so it is tested on the JVM, and
// an Android app can use it as it is. The Keystore identity, the screens and the foreground
// service are built into the host app afterwards.
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    alias(libs.plugins.kotlin.jvm)
    alias(libs.plugins.kotlin.serialization)
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin {
    compilerOptions {
        jvmTarget.set(JvmTarget.JVM_17)
    }
}

dependencies {
    implementation(libs.kotlinx.serialization.json)
    // The bridge's own HTTP client. It trusts one pinned certificate and nothing else; the chat
    // app's provider clients are not touched (docs/adr/0008, "Consequences").
    implementation(libs.okhttp)

    testImplementation(libs.junit)
    testImplementation(libs.json.schema.validator)
}

tasks.test {
    useJUnit()
    // The tests read the protocol's schemas and examples, and the sources of both programs.
    systemProperty("geeg.repo", rootProject.projectDir.absolutePath)
    // The end-to-end test runs only when it is given the laptop's listener to talk to:
    // scripts/check.ps1 passes -Pgeeg.probe=<path to geeg-listener-probe.exe>.
    (project.findProperty("geeg.probe") as String?)?.let { systemProperty("geeg.probe", it) }
    testLogging {
        events("failed")
        showStandardStreams = false
    }
}
