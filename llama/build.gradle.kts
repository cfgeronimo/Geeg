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
        // cfg, Dec 16: "Add the faster build". With -PfarmArm=fast the farm build keeps the N30's
        // dot-product code instead, for the newer workers P5 to P8 (Moto G 5G 2024, Pixel 4, 4a),
        // so their timings come closer to the N30's. It dies on P1 to P4 (Snapdragon 835).
        create("farm") {
            initWith(getByName("debug"))
            if (project.findProperty("farmArm") != "fast") {
                externalNativeBuild {
                    cmake { arguments += "-DGEEG_ARM_BASELINE=ON" }
                }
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
