import Flutter
import LocalAuthentication
import Security
import UIKit

@main
@objc class AppDelegate: FlutterAppDelegate, FlutterImplicitEngineDelegate {
  override func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
  ) -> Bool {
    return super.application(application, didFinishLaunchingWithOptions: launchOptions)
  }

  func didInitializeImplicitFlutterEngine(_ engineBridge: FlutterImplicitEngineBridge) {
    GeneratedPluginRegistrant.register(with: engineBridge.pluginRegistry)
    // 1.1.0: llave del teléfono (Secure Enclave) para firmar cada checada.
    if let registrar = engineBridge.pluginRegistry.registrar(forPlugin: "DeviceKeyPlugin") {
      DeviceKeyPlugin.register(with: registrar)
    }
  }
}

/// 1.1.0 · Llave del teléfono en el Secure Enclave (EC P-256). La llave privada no sale del iPhone y el sistema solo
/// la deja firmar después de Face ID, Touch ID o el código del iPhone (.userPresence). El Hub verifica la firma de
/// cada checada con la llave pública registrada al activar.
final class DeviceKeyPlugin: NSObject, FlutterPlugin {
  private static let tag = "mx.caneit.asistencia.devicekey.v1".data(using: .utf8)!
  // DER prefix of a P-256 SubjectPublicKeyInfo; followed by the 65-byte uncompressed point.
  private static let spkiPrefix: [UInt8] = [0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01,
                                             0x06, 0x08, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00]

  static func register(with registrar: FlutterPluginRegistrar) {
    let channel = FlutterMethodChannel(name: "mx.caneit.asistencia/device_key", binaryMessenger: registrar.messenger())
    registrar.addMethodCallDelegate(DeviceKeyPlugin(), channel: channel)
  }

  func handle(_ call: FlutterMethodCall, result: @escaping FlutterResult) {
    let args = call.arguments as? [String: Any] ?? [:]
    switch call.method {
    case "publicKey":
      result(publicKey(fresh: args["fresh"] as? Bool ?? false))
    case "sign":
      let message = (args["message"] as? String ?? "").data(using: .utf8)!
      let reason = args["subtitle"] as? String ?? args["title"] as? String ?? "Confirma tu checada"
      DispatchQueue.global(qos: .userInitiated).async {
        let answer = self.sign(message, reason: reason)
        DispatchQueue.main.async { result(answer) }
      }
    default:
      result(FlutterMethodNotImplemented)
    }
  }

  private func passcodeSet() -> Bool {
    var error: NSError?
    return LAContext().canEvaluatePolicy(.deviceOwnerAuthentication, error: &error)
  }

  private func findKey() -> SecKey? {
    let query: [String: Any] = [kSecClass as String: kSecClassKey, kSecAttrApplicationTag as String: DeviceKeyPlugin.tag,
                                kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom, kSecReturnRef as String: true]
    var item: CFTypeRef?
    guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess, let found = item else { return nil }
    return (found as! SecKey)
  }

  private func deleteKey() {
    let query: [String: Any] = [kSecClass as String: kSecClassKey, kSecAttrApplicationTag as String: DeviceKeyPlugin.tag]
    SecItemDelete(query as CFDictionary)
  }

  private func publicKey(fresh: Bool) -> [String: String] {
    guard passcodeSet() else { return ["error": "NO_LOCK"] }
    if fresh { deleteKey() }
    var key = findKey()
    if key == nil {
      guard let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenPasscodeSetThisDeviceOnly,
                                                         [.privateKeyUsage, .userPresence], nil) else {
        return ["error": "FAILED", "message": "No se pudo preparar la llave."]
      }
      let attributes: [String: Any] = [
        kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
        kSecAttrKeySizeInBits as String: 256,
        kSecAttrTokenID as String: kSecAttrTokenIDSecureEnclave,
        kSecPrivateKeyAttrs as String: [kSecAttrIsPermanent as String: true,
                                        kSecAttrApplicationTag as String: DeviceKeyPlugin.tag,
                                        kSecAttrAccessControl as String: access],
      ]
      var error: Unmanaged<CFError>?
      key = SecKeyCreateRandomKey(attributes as CFDictionary, &error)
      if key == nil { return ["error": "FAILED", "message": "Este iPhone no permite crear la llave segura."] }
    }
    guard let pub = SecKeyCopyPublicKey(key!), let point = SecKeyCopyExternalRepresentation(pub, nil) as Data? else {
      return ["error": "FAILED", "message": "No se pudo leer la llave pública."]
    }
    var spki = Data(DeviceKeyPlugin.spkiPrefix)
    spki.append(point)
    return ["key": spki.base64EncodedString(), "kind": "ios-secure-enclave"]
  }

  private func sign(_ message: Data, reason: String) -> [String: String] {
    guard passcodeSet() else { return ["error": "NO_LOCK"] }
    guard let key = findKey() else { return ["error": "NO_KEY"] }
    let context = LAContext()
    context.localizedReason = reason
    var probe: NSError?
    let biometric = context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &probe)
    // The system asks for Face ID / Touch ID / passcode because of the key's access control.
    let query: [String: Any] = [kSecClass as String: kSecClassKey, kSecAttrApplicationTag as String: DeviceKeyPlugin.tag,
                                kSecReturnRef as String: true, kSecUseAuthenticationContext as String: context]
    var item: CFTypeRef?
    let keyRef: SecKey = SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess ? (item as! SecKey) : key
    var error: Unmanaged<CFError>?
    guard let signature = SecKeyCreateSignature(keyRef, .ecdsaSignatureMessageX962SHA256, message as CFData, &error) as Data? else {
      let code = (error?.takeRetainedValue() as Error?).map { ($0 as NSError).code } ?? 0
      if code == Int(errSecUserCanceled) || code == LAError.userCancel.rawValue || code == LAError.appCancel.rawValue
          || code == LAError.systemCancel.rawValue {
        return ["error": "CANCELLED"]
      }
      if code == LAError.biometryLockout.rawValue { return ["error": "LOCKOUT"] }
      return ["error": "FAILED", "message": "No se pudo confirmar (código \(code))."]
    }
    return ["signature": signature.base64EncodedString(), "method": biometric ? "biometric" : "device_credential"]
  }
}
