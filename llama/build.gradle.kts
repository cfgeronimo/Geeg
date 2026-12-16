plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.android)
}

// llama.cpp compiled for the phone (arm64 only). The JVM unit tests never load it.
android {
    namespace = "app.geeg.llama"
    compileSdk = 35

    defaultConfig {
        minSdk = 26
        ndk { abiFilters += "arm64-v8a" }
        externalNativeBuild {
            cmake {
                arguments += listOf("-DANDROID_STL=c++_shared", "-DCMAKE_BUILD_TYPE=Release")
            }
        }
    }

    buildTypes {
        // The app's farm build (worker phones) picks this up by name: plain ARMv8.0 code, so the
        // phone model also loads on the Snapdragon 835 phones. Slower than the N30 build, which is
        // unchanged; farm timings from it say nothing about the N30.
        create("farm") {
            initWith(getByName("debug"))
            externalNativeBuild {
                cmake { arguments += "-DGEEG_ARM_BASELINE=ON" }
            }
        }
    }

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}
