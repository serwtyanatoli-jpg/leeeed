plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.luminaled.app"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.luminaled.app"
        minSdk = 26
        targetSdk = 34
        versionCode = 10
        versionName = "4.6.0"
    }

    buildFeatures {
        buildConfig = true
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            // Opt in only on the publisher's machine. Existing GitHub APKs
            // use this certificate, which Android requires for in-place updates.
            if (providers.gradleProperty("leeeedUseExistingApkCertificate").orNull == "true") {
                signingConfig = signingConfigs.getByName("debug")
            }
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

dependencies {
    testImplementation("junit:junit:4.13.2")
    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.appcompat:appcompat:1.7.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")
}
