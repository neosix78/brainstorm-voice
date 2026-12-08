import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
}

// Firma del negozio: le APK distribuite sono SEMPRE firmate con questa chiave.
// Il keystore debug standard ha firma diversa: chi passa dalla debug deve
// disinstallare la release (i permessi si azzerano), altrimenti l'app crasha. Il keystore debug standard (@android:debug)
// ha firma diversa: installandola serve disinstallare, coi permessi si azzera
// tutto e l'app crasha all'avvio. Lettura dei credenziali fuori dal repo.
val bancoDir = File(System.getProperty("user.home"), "PrezziSmartBanco")
val bancoProps = Properties().apply {
    val f = File(bancoDir, "keystore.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "it.prezzismart.brainstorm"
    compileSdk = 36

    defaultConfig {
        applicationId = "it.prezzismart.brainstorm"
        minSdk = 26
        targetSdk = 36
        versionCode = 20
        versionName = "0.4.6"

        // Solo arm64: dimezza l'APK (onnxruntime multi-abi pesa ~60 MB)
        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    signingConfigs {
        if (bancoProps.isNotEmpty()) {
            create("prezzismart") {
                storeFile = File(bancoDir, bancoProps.getProperty("storeFile"))
                storePassword = bancoProps.getProperty("storePassword")
                keyAlias = bancoProps.getProperty("keyAlias")
                keyPassword = bancoProps.getProperty("keyPassword")
            }
        }
    }
    buildTypes {
        debug {
            if (bancoProps.isNotEmpty()) {
                signingConfig = signingConfigs.getByName("prezzismart")
            }
        }
        release {
            // SENZA questo la assembleRelease produceva app-release-UNSIGNED.apk
            // e la firma andava applicata a mano; le APK consegnate restavano
            // firmabili solo col cert storico se nessuno se ne ricordava.
            isMinifyEnabled = false
            if (bancoProps.isNotEmpty()) {
                signingConfig = signingConfigs.getByName("prezzismart")
            }
        }
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    packaging {
        resources.excludes += "/META-INF/{AL2.0,LGPL2.1}"
    }
}

kotlin {
    compilerOptions {
        jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17)
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.ui)
    implementation(libs.androidx.ui.tooling.preview)
    implementation(libs.androidx.material3)
    implementation(libs.okhttp)
    implementation(libs.onnxruntime)
}
