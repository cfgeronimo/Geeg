import java.util.zip.ZipEntry
import java.util.zip.ZipFile
import java.util.zip.ZipOutputStream

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
}

// The sherpa-onnx Android library, fetched once from its GitHub release into third_party/ (not in git).
val sherpaVersion = "1.13.8"
val sherpaAar = rootProject.file("third_party/sherpa-onnx-$sherpaVersion.aar")
val fetchSherpaOnnx by tasks.registering {
    outputs.file(sherpaAar)
    doLast {
        if (!sherpaAar.isFile) {
            sherpaAar.parentFile.mkdirs()
            val url = "https://github.com/k2-fsa/sherpa-onnx/releases/download/v$sherpaVersion/sherpa-onnx-$sherpaVersion.aar"
            uri(url).toURL().openStream().use { input -> sherpaAar.outputStream().use { input.copyTo(it) } }
        }
    }
}
tasks.named("preBuild") { dependsOn(fetchSherpaOnnx) }

// speech-android (soniqo, Apache-2.0): a second hearing engine for calls (Parakeet-EOU streaming
// speech-to-text and Smart Turn end-of-turn). Fetched once from Maven Central into third_party/.
// Its AAR carries its own libonnxruntime.so (ONNX Runtime 1.27), which clashes with sherpa-onnx's
// (1.28) because both have the same file name. So the copy is patched: its ONNX Runtime is renamed
// to a name of the same length, the two libraries that point at it are edited in place, its own
// C++ runtime is dropped (llama's is used) and only arm64 is kept.
val soniqoVersion = "0.0.29"
val soniqoRaw = rootProject.file("third_party/soniqo-speech-$soniqoVersion.aar")
val soniqoAar = rootProject.file("third_party/soniqo-speech-$soniqoVersion-geeg2.aar")
val fetchSoniqoSpeech by tasks.registering {
    outputs.file(soniqoAar)
    doLast {
        if (!soniqoAar.isFile) {
            soniqoAar.parentFile.mkdirs()
            if (!soniqoRaw.isFile) {
                val url = "https://repo1.maven.org/maven2/audio/soniqo/speech/$soniqoVersion/speech-$soniqoVersion.aar"
                uri(url).toURL().openStream().use { input -> soniqoRaw.outputStream().use { input.copyTo(it) } }
            }
            val from = "libonnxruntime.so".toByteArray()
            val to = "libonnxrt_sq_x.so".toByteArray()
            check(from.size == to.size)
            fun ByteArray.swapName(): ByteArray {
                val out = copyOf()
                var i = 0
                while (i <= out.size - from.size) {
                    if ((from.indices).all { out[i + it] == from[it] }) {
                        to.copyInto(out, i); i += from.size
                    } else i++
                }
                return out
            }
            ZipFile(soniqoRaw).use { zip ->
                ZipOutputStream(soniqoAar.outputStream()).use { out ->
                    for (entry in zip.entries()) {
                        val name = entry.name
                        if (name.startsWith("jni/") && !name.startsWith("jni/arm64-v8a/") && name != "jni/") continue
                        if (name.endsWith("/libc++_shared.so")) continue
                        var bytes = zip.getInputStream(entry).use { it.readBytes() }
                        var outName = name
                        if (name.endsWith(".so")) bytes = bytes.swapName()
                        // It asks apps to compile against API 37; Geeg compiles against 35 (AGP 8.7).
                        // Its calls run on minSdk 26 and up, so only the compile check is lowered.
                        if (name.endsWith("aar-metadata.properties")) {
                            bytes = String(bytes).lines().joinToString("\n") { line ->
                                when {
                                    line.startsWith("minCompileSdk=") -> "minCompileSdk=35"
                                    else -> line
                                }
                            }.toByteArray()
                        }
                        if (name.endsWith("/libonnxruntime.so")) outName = name.replace("libonnxruntime.so", "libonnxrt_sq_x.so")
                        out.putNextEntry(ZipEntry(outName))
                        out.write(bytes)
                        out.closeEntry()
                    }
                }
            }
        }
    }
}
tasks.named("preBuild") { dependsOn(fetchSoniqoSpeech) }

android {
    namespace = "app.geeg"
    compileSdk = 35

    defaultConfig {
        applicationId = "app.geeg"
        minSdk = 26
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
        // Only the N30's arm64 (llama and speech-android ship nothing else); drops ~7 MB of 32-bit copies.
        ndk { abiFilters += "arm64-v8a" }
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
        // The live app talks to the laptop app on 8770. The farm build below overrides both.
        buildConfigField("boolean", "FARM", "false")
        buildConfigField("String", "LAPTOP_PORT", "\"8770\"")
        // Only the "geegee" build type below turns this on.
        buildConfigField("boolean", "GEEGEE", "false")
    }

    buildTypes {
        release {
            isMinifyEnabled = false
        }
        // Finish plan step 8: the test-farm build for the worker phones. Its own package name
        // (app.geeg.test), made-up seed memory, the laptop sandbox port instead of the live 8770,
        // no root grants, and it refuses to start on the N30. Build: gradlew :app:assembleFarm
        // :app:assembleFarmAndroidTest. Sandbox port: -PfarmPort=NNNN (default 8779).
        create("farm") {
            initWith(getByName("debug"))
            applicationIdSuffix = ".test"
            matchingFallbacks += "debug"
            buildConfigField("boolean", "FARM", "true")
            buildConfigField("String", "LAPTOP_PORT", "\"${(project.findProperty("farmPort") ?: "8779")}\"")
        }
        // Geegee (cfg, Dec 18): the same code as its own app beside Geeg on the N30. Its own package
        // (app.geegee, set below), name and icon (src/geegee/res), and the conductor screen with its
        // helpers switched on from the first start (app.geeg.Geegee, AssistSettings.GEEGEE). It is a
        // debug build for cfg's own phone, so it carries the starter memory like the live builds.
        // Build: gradlew :app:assembleGeegee. Remove: this block, the two lines for it below,
        // src/geegee and app.geeg.dot.
        create("geegee") {
            initWith(getByName("debug"))
            matchingFallbacks += "debug"
            buildConfigField("boolean", "GEEGEE", "true")
        }
    }
    // Geeg's starter memory (seed_v*.tsv) has lines about cfg, so it is packed into the live builds
    // only. The farm build gets no seed file at all; its memory is Farm.SEED, made up.
    sourceSets {
        getByName("debug").assets.srcDir("src/live/assets")
        getByName("release").assets.srcDir("src/live/assets")
        getByName("geegee").assets.srcDir("src/live/assets")
    }
    // Instrumented tests (app/src/androidTest) run against the farm build only, never the live package.
    testBuildType = "farm"
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    packaging {
        // Both llama.cpp and sherpa-onnx bring the C++ runtime.
        jniLibs { pickFirsts += "**/libc++_shared.so" }
    }
    testOptions {
        unitTests {
            isIncludeAndroidResources = true
        }
    }
}

// A build type can only add a suffix to the package name; Geegee gets a name of its own, so it
// installs beside app.geeg with its own data and never as an update of it.
androidComponents {
    onVariants(selector().withBuildType("geegee")) { variant ->
        variant.applicationId.set("app.geegee")
        // Geegee has releases of its own. 1.0.0 is the first one cfg called done (Dec 18, 2026); the
        // number shows at the foot of its menu. Raise the code with every release, or the phone
        // takes the new build for an old one.
        variant.outputs.forEach { output ->
            output.versionName.set("1.0.0")
            output.versionCode.set(100)
        }
    }
}

dependencies {
    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.datastore.preferences)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.okhttp)
    implementation(libs.mlkit.text.recognition)
    implementation(project(":llama"))
    // sherpa-onnx (speech recognition, VAD, voices) is not on Maven Central; see the task below.
    implementation(files(sherpaAar))
    // speech-android, patched (see fetchSoniqoSpeech). A local AAR brings no dependencies, so its
    // runtime needs are listed here (it asks for okhttp 5; the calls it makes exist in 4.12).
    implementation(files(soniqoAar))
    implementation(libs.androidx.work.runtime)
    implementation(libs.anthropic.java)
    implementation(libs.openai.java)
    debugImplementation(libs.compose.ui.tooling)
    debugImplementation(libs.compose.ui.test.manifest)

    androidTestImplementation(libs.junit)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation("androidx.test:runner:1.6.2")
    androidTestImplementation("androidx.test.ext:junit:1.2.1")
    androidTestImplementation(libs.kotlinx.coroutines.test)

    testImplementation(platform(libs.compose.bom))
    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.robolectric)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.compose.ui.test.junit4)
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

// Finish plan step 8: the farm APK goes onto worker phones, so nothing about a real person may be
// packed into it. This runs after every assembleFarm and fails the build if the APK holds a starter
// memory file (assets/**/seed*) or any asset line in the memory pack format for a personal category.
val verifyFarmApk by tasks.registering {
    doLast {
        val apk = layout.buildDirectory.file("outputs/apk/farm/app-farm.apk").get().asFile
        check(apk.isFile) { "verifyFarmApk: no farm APK at $apk" }
        val personal = Regex("""^(SELF|FACT|PREFERENCE|PERSON|EVENT|PLAN|NOTE)\t""")
        val problems = mutableListOf<String>()
        ZipFile(apk).use { zip ->
            for (entry in zip.entries()) {
                if (!entry.name.startsWith("assets/") || entry.isDirectory) continue
                val file = entry.name.substringAfterLast('/')
                if (file.startsWith("seed", ignoreCase = true)) problems += "${entry.name}: a starter memory file"
                if (file.substringAfterLast('.', "").lowercase() in setOf("tsv", "txt", "md", "json", "jsonl", "csv")) {
                    val hits = zip.getInputStream(entry).bufferedReader().useLines { lines -> lines.count { personal.containsMatchIn(it) } }
                    if (hits > 0) problems += "${entry.name}: $hits memory-pack lines"
                }
            }
        }
        check(problems.isEmpty()) { "The farm APK must hold made-up data only:\n" + problems.joinToString("\n") }
        println("verifyFarmApk: ok, no starter memory in ${apk.name}")
    }
}
tasks.matching { it.name == "assembleFarm" }.configureEach { finalizedBy(verifyFarmApk) }
