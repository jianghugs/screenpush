plugins {
    id("com.android.application")
}

android {
    namespace = "com.dsh.screenpush"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.dsh.screenpush"
        minSdk = 29
        targetSdk = 34
        versionCode = 8
        versionName = "3.2"
    }

    buildTypes {
        getByName("debug") {
            isMinifyEnabled = false
        }
        getByName("release") {
            isMinifyEnabled = false
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_1_8
        targetCompatibility = JavaVersion.VERSION_1_8
    }
}

dependencies {
    implementation("com.github.pedroSG94.RootEncoder:library:2.8.2")
}
