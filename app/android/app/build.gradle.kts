import java.io.FileInputStream
import java.util.Properties

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Firma de CANE-IT: android/key.properties (no se distribuye; ver FIRMA.md).
val keyProps = Properties()
val keyFile: File = rootProject.file("key.properties")
if (keyFile.exists()) FileInputStream(keyFile).use { stream -> keyProps.load(stream) }

android {
    namespace = "mx.caneit.asistencia"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "mx.caneit.asistencia"
        // Android 7.0+ (huella con BiometricPrompt, almacenamiento cifrado con Keystore).
        minSdk = 24
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        if (keyFile.exists()) {
            create("release") {
                storeFile = file(keyProps.getProperty("storeFile"))
                storePassword = keyProps.getProperty("storePassword")
                keyAlias = keyProps.getProperty("keyAlias")
                keyPassword = keyProps.getProperty("keyPassword")
            }
        }
    }

    // Teléfonos reales: ARM de 32 y 64 bits. Las librerías x86 del lector de códigos solo sirven en emuladores
    // y añaden ~11 MB; se quitan del paquete de producción.
    // x86 de 32 bits nunca se empaca: Flutter no tiene motor x86, y una carpeta lib/x86 incompleta haría que un
    // emulador de 32 bits (Nox Android 7) dejara de usar su traductor ARM y la app se cerrara al abrir.
    // -Pcaneit.emulator=true conserva x86_64 para el APK de emuladores (Nox / LDPlayer / BlueStacks de 64 bits).
    packaging { jniLibs { excludes += listOf("lib/x86/**") } }
    if (!project.hasProperty("caneit.emulator")) {
        packaging { jniLibs { excludes += listOf("lib/x86_64/**") } }
    }

    buildTypes {
        release {
            // 1.1.0 (auditoría externa 4.3): una compilación de producción SOLO se firma con la llave de CANE-IT.
            // Nunca cae a la firma de depuración: sin android/key.properties la compilación release se detiene (abajo).
            if (keyFile.exists()) signingConfig = signingConfigs.getByName("release")
            isMinifyEnabled = true
            isShrinkResources = true
        }
    }
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}

// Falla cerrada: cualquier tarea release (APK o AAB) se detiene al empezar si falta la llave de CANE-IT.
tasks.matching { it.name == "preReleaseBuild" }.configureEach {
    doFirst {
        if (!keyFile.exists()) {
            throw GradleException("Falta android/key.properties con la llave de firma de CANE-IT (ver FIRMA.md). " +
                "No se genera un APK/AAB de producción con la firma de depuración.")
        }
    }
}

dependencies {
    // 1.1.0: BiometricPrompt con CryptoObject para firmar cada checada con la llave del teléfono.
    implementation("androidx.biometric:biometric:1.1.0")
}
