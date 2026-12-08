package mx.caneit.asistencia

import android.app.KeyguardManager
import android.content.Context
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.security.keystore.UserNotAuthenticatedException
import android.util.Base64
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_STRONG
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_WEAK
import androidx.biometric.BiometricManager.Authenticators.DEVICE_CREDENTIAL
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import io.flutter.embedding.android.FlutterFragmentActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec

/**
 * FlutterFragmentActivity: requerido para confirmar con huella, rostro o PIN.
 *
 * 1.1.0 · Llave del teléfono: un par EC P-256 que vive en el hardware seguro (Keystore / StrongBox). La llave privada
 * no sale del teléfono y Android solo la deja firmar justo después de desbloquear con huella, rostro o PIN. El Hub
 * guarda la llave pública y verifica la firma de cada checada (una app modificada ya no puede «decir» que hubo huella).
 */
class MainActivity : FlutterFragmentActivity() {
    private val alias = "caneit-device-key-v1"
    private val channelName = "mx.caneit.asistencia/device_key"

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, channelName).setMethodCallHandler { call, result ->
            try {
                when (call.method) {
                    "publicKey" -> result.success(publicKey(call.argument<Boolean>("fresh") == true))
                    "sign" -> sign(call.argument<String>("message") ?: "", call.argument<String>("title") ?: "Confirma tu checada",
                        call.argument<String>("subtitle"), result)
                    else -> result.notImplemented()
                }
            } catch (e: Exception) {
                result.error("FAILED", e.message ?: e.javaClass.simpleName, null)
            }
        }
    }

    private fun keyStore(): KeyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }

    private fun deviceSecure(): Boolean =
        (getSystemService(Context.KEYGUARD_SERVICE) as KeyguardManager).isDeviceSecure

    /** Returns {key: base64 SPKI, kind} or {error: "NO_LOCK"} when the phone has no screen lock. */
    private fun publicKey(fresh: Boolean): Map<String, String> {
        if (!deviceSecure()) return mapOf("error" to "NO_LOCK")
        val ks = keyStore()
        if (fresh && ks.containsAlias(alias)) ks.deleteEntry(alias)
        if (!ks.containsAlias(alias)) {
            val strongBox = Build.VERSION.SDK_INT >= Build.VERSION_CODES.P &&
                packageManager.hasSystemFeature("android.hardware.strongbox_keystore")
            try {
                generate(strongBox)
            } catch (e: Exception) {
                if (!strongBox) throw e
                generate(false)
            }
        }
        val cert = keyStore().getCertificate(alias)
        val kind = getSharedPreferences("device_key", MODE_PRIVATE).getString("kind", "android-keystore") ?: "android-keystore"
        return mapOf("key" to Base64.encodeToString(cert.publicKey.encoded, Base64.NO_WRAP), "kind" to kind)
    }

    private fun generate(strongBox: Boolean) {
        val builder = KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_SIGN)
            .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setUserAuthenticationRequired(true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            // Adding a fingerprint already requires the PIN: the key stays valid (no forced re-activation).
            builder.setInvalidatedByBiometricEnrollment(false)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            // Every signature needs its own unlock with a strong biometric or the phone's PIN/pattern/password.
            builder.setUserAuthenticationParameters(0, KeyProperties.AUTH_BIOMETRIC_STRONG or KeyProperties.AUTH_DEVICE_CREDENTIAL)
        } else {
            @Suppress("DEPRECATION")
            builder.setUserAuthenticationValidityDurationSeconds(20)
        }
        if (strongBox && Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) builder.setIsStrongBoxBacked(true)
        KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, "AndroidKeyStore").apply {
            initialize(builder.build())
            generateKeyPair()
        }
        getSharedPreferences("device_key", MODE_PRIVATE).edit()
            .putString("kind", if (strongBox) "android-strongbox" else "android-keystore").apply()
    }

    private fun sign(message: String, title: String, subtitle: String?, result: MethodChannel.Result) {
        if (!deviceSecure()) { result.success(mapOf("error" to "NO_LOCK")); return }
        val ks = keyStore()
        if (!ks.containsAlias(alias)) { result.success(mapOf("error" to "NO_KEY")); return }
        val privateKey = ks.getKey(alias, null) as PrivateKey
        val data = message.toByteArray(Charsets.UTF_8)
        val main = Handler(Looper.getMainLooper())
        var answered = false
        fun answer(value: Map<String, String>) { if (!answered) { answered = true; main.post { result.success(value) } } }

        val perUse = Build.VERSION.SDK_INT >= Build.VERSION_CODES.R
        val signature = Signature.getInstance("SHA256withECDSA")
        if (perUse) signature.initSign(privateKey)

        val callback = object : BiometricPrompt.AuthenticationCallback() {
            override fun onAuthenticationSucceeded(res: BiometricPrompt.AuthenticationResult) {
                val method = if (res.authenticationType == BiometricPrompt.AUTHENTICATION_RESULT_TYPE_BIOMETRIC) "biometric" else "device_credential"
                try {
                    val s = if (perUse) res.cryptoObject!!.signature!! else Signature.getInstance("SHA256withECDSA").apply { initSign(privateKey) }
                    s.update(data)
                    answer(mapOf("signature" to Base64.encodeToString(s.sign(), Base64.NO_WRAP), "method" to method))
                } catch (e: UserNotAuthenticatedException) {
                    // Android 7–10 with a «weak» face unlock: the secure hardware needs the PIN or a fingerprint.
                    answer(mapOf("error" to "NEEDS_PIN"))
                } catch (e: Exception) {
                    answer(mapOf("error" to "FAILED", "message" to (e.message ?: e.javaClass.simpleName)))
                }
            }

            override fun onAuthenticationError(code: Int, msg: CharSequence) {
                val error = when (code) {
                    BiometricPrompt.ERROR_USER_CANCELED, BiometricPrompt.ERROR_NEGATIVE_BUTTON, BiometricPrompt.ERROR_CANCELED,
                    BiometricPrompt.ERROR_TIMEOUT -> "CANCELLED"
                    BiometricPrompt.ERROR_LOCKOUT, BiometricPrompt.ERROR_LOCKOUT_PERMANENT -> "LOCKOUT"
                    BiometricPrompt.ERROR_NO_DEVICE_CREDENTIAL -> "NO_LOCK"
                    else -> "FAILED"
                }
                answer(mapOf("error" to error, "message" to msg.toString()))
            }
        }
        val authenticators = if (perUse) BIOMETRIC_STRONG or DEVICE_CREDENTIAL else BIOMETRIC_WEAK or DEVICE_CREDENTIAL
        val info = BiometricPrompt.PromptInfo.Builder()
            .setTitle(title)
            .apply { if (!subtitle.isNullOrBlank()) setSubtitle(subtitle) }
            .setAllowedAuthenticators(authenticators)
            .setConfirmationRequired(false)
            .build()
        val prompt = BiometricPrompt(this, ContextCompat.getMainExecutor(this), callback)
        if (perUse) prompt.authenticate(info, BiometricPrompt.CryptoObject(signature)) else prompt.authenticate(info)
    }
}
