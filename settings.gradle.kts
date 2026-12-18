pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}
rootProject.name = "Geeg"
include(":app")
// Phase 2: the device bridge, a plain Kotlin library for the JVM (docs/adr/0011). It is not part
// of the chat app, and `app/` does not depend on it.
include(":mobile:devicebridge")
