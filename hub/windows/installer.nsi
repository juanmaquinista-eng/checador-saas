; CANE-IT Attendance Hub · instalador gráfico de Windows (NSIS 3, Unicode)
; Compilar:  makensis -DVERSION=0.6.0 -DSTAGE=<carpeta preparada> -DOUTFILE=<exe> installer.nsi

Unicode true
ManifestDPIAware true
SetCompressor /SOLID lzma
RequestExecutionLevel admin

!ifndef VERSION
  !define VERSION "0.6.0"
!endif
!define PRODUCT "CANE-IT Attendance Hub"
!define PUBLISHER "CANE-IT Integration & Development"
!define SERVICE "CANEITAttendanceHub"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\CANEITAttendanceHub"
!define RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"
!define FIREWALL_RULE "CANE-IT Attendance Hub (HTTPS)"
!define LOCAL_HTTP_PORT "8780"

Name "${PRODUCT}"
OutFile "${OUTFILE}"
InstallDir "$PROGRAMFILES64\CANE-IT\Attendance Hub"
BrandingText "${PRODUCT} ${VERSION}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1034 "ProductName" "${PRODUCT}"
VIAddVersionKey /LANG=1034 "CompanyName" "${PUBLISHER}"
VIAddVersionKey /LANG=1034 "FileDescription" "Instalador de ${PRODUCT}"
VIAddVersionKey /LANG=1034 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1034 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1034 "LegalCopyright" "© 2026 CANE-IT"

!include "MUI2.nsh"
!include "nsDialogs.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!include "FileFunc.nsh"
!include "TextFunc.nsh"

Var DataDir
Var IsUpdate
Var Port
Var PortField
Var GuardResult
Var Mode              ; install | update | repair (uninstall runs and quits)
Var InstalledVersion
Var RadInstall
Var RadUpdate
Var RadRepair
Var RadUninstall
Var FinishTitle
Var FinishText

!define MUI_ICON "assets\caneit.ico"
!define MUI_UNICON "assets\caneit.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP "assets\wizard.bmp"
!define MUI_UNWELCOMEFINISHPAGE_BITMAP "assets\wizard.bmp"
!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_RIGHT
!define MUI_HEADERIMAGE_BITMAP "assets\header.bmp"
!define MUI_ABORTWARNING
!define MUI_ABORTWARNING_TEXT "¿Cancelar la instalación de ${PRODUCT}?"

!define MUI_WELCOMEPAGE_TITLE "Bienvenido a ${PRODUCT} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "Este asistente instala, actualiza, repara o desinstala la plataforma de checadas móviles integrada con Suprema BioStar X.$\r$\n$\r$\nSe instalarán:$\r$\n  • El servicio de Windows «${PRODUCT}» (inicia solo con el equipo).$\r$\n  • El portal web seguro (HTTPS) para administrar todo.$\r$\n  • Un icono junto al reloj para ver el estado.$\r$\n  • El «Administrador de servicios CANE-IT» para iniciar, detener, instalar o desinstalar servicios.$\r$\n$\r$\nAl terminar se abrirá el asistente de configuración en tu navegador."
!insertmacro MUI_PAGE_WELCOME
Page custom MaintenancePage MaintenancePageLeave
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipOnUpdate
!insertmacro MUI_PAGE_LICENSE "LICENCIA.txt"
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipOnUpdate
!insertmacro MUI_PAGE_DIRECTORY
Page custom PortPage PortPageLeave
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "$FinishTitle"
!define MUI_FINISHPAGE_TEXT "$FinishText"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Abrir CANE-IT en el navegador"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenPanel
!define MUI_FINISHPAGE_SHOWREADME "$INSTDIR\Guia-de-instalacion.pdf"
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Ver la guía de instalación"
!define MUI_FINISHPAGE_SHOWREADME_NOTCHECKED
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Spanish"

; ------------------------------------------------------------------ helpers
!macro Hidden CMD
  nsExec::ExecToLog `${CMD}`
  Pop $0
!macroend

!macro SetEnv NAME VALUE
  System::Call 'Kernel32::SetEnvironmentVariable(t "${NAME}", t "${VALUE}")i'
!macroend

Function SkipOnUpdate
  ${If} $IsUpdate == "1"
    Abort
  ${EndIf}
FunctionEnd

Function .onInit
  SetShellVarContext all
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "${PRODUCT} requiere Windows de 64 bits." /SD IDOK
    Abort
  ${EndIf}
  ${IfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "${PRODUCT} requiere Windows 10, Windows 11 o Windows Server 2016 o posterior." /SD IDOK
    Abort
  ${EndIf}
  SetRegView 64
  StrCpy $DataDir "$APPDATA\CANE-IT\AttendanceHub"
  StrCpy $Port "8443"
  StrCpy $IsUpdate "0"
  StrCpy $Mode "install"
  StrCpy $InstalledVersion ""
  ReadRegStr $0 HKLM "${UNINST_KEY}" "InstallLocation"
  ${If} $0 != ""
  ${AndIf} ${FileExists} "$0\*.*"
    ; Ya instalado (aunque esté dañado): solo se ofrece actualizar, reparar o desinstalar.
    StrCpy $INSTDIR $0
    ReadRegStr $InstalledVersion HKLM "${UNINST_KEY}" "DisplayVersion"
    ${If} $InstalledVersion == ""
      StrCpy $InstalledVersion "?"
    ${EndIf}
    StrCpy $IsUpdate "1"
    ${If} $InstalledVersion == "${VERSION}"
      StrCpy $Mode "repair"
    ${Else}
      StrCpy $Mode "update"
    ${EndIf}
  ${EndIf}
  Call SetFinishTexts
  ${If} ${FileExists} "$DataDir\config\caneit.env"
    ${ConfigRead} "$DataDir\config\caneit.env" "HTTPS_PORT=" $1
    ${If} $1 != ""
      StrCpy $Port $1
    ${EndIf}
  ${EndIf}
FunctionEnd

Function SetFinishTexts
  ${If} $Mode == "repair"
    StrCpy $FinishTitle "${PRODUCT} quedó reparado"
    StrCpy $FinishText "Se volvieron a copiar los archivos del programa y a registrar el servicio, el firewall y los accesos directos.$\r$\n$\r$\nTus datos, licencias y configuración no se modificaron."
  ${ElseIf} $Mode == "update"
    StrCpy $FinishTitle "${PRODUCT} se actualizó a ${VERSION}"
    StrCpy $FinishText "Se respaldó la base de datos antes de actualizar y el servicio ya está en ejecución con la versión nueva.$\r$\n$\r$\nTus datos, licencias y configuración se conservaron."
  ${Else}
    StrCpy $FinishTitle "${PRODUCT} quedó instalado"
    StrCpy $FinishText "El servicio ya está en ejecución.$\r$\n$\r$\nTermina la configuración en el navegador: crearás el administrador, conectarás BioStar X y, si quieres, el acceso remoto.$\r$\n$\r$\nEl navegador mostrará un aviso de certificado la primera vez: es el certificado propio de este servidor. Elige «Configuración avanzada» → «Continuar»."
  ${EndIf}
FunctionEnd

; ------------------------------------------------------------------ mantenimiento
!macro OptionRow VAR TOP DTOP TITLE DETAIL
  ${NSD_CreateRadioButton} 0 ${TOP} 100% 12u "${TITLE}"
  Pop ${VAR}
  ${NSD_CreateLabel} 13u ${DTOP} 95% 18u "${DETAIL}"
  Pop $0
!macroend

Function MaintenancePage
  !insertmacro MUI_HEADER_TEXT "¿Qué quieres hacer?" "Instalar, actualizar, reparar o desinstalar ${PRODUCT}."
  nsDialogs::Create 1018
  Pop $0
  ${If} $InstalledVersion == ""
    ${NSD_CreateLabel} 0 0 100% 14u "${PRODUCT} no está instalado en este equipo."
  ${Else}
    ${NSD_CreateLabel} 0 0 100% 14u "Ya está instalada la versión $InstalledVersion en $INSTDIR."
  ${EndIf}
  Pop $0
  !insertmacro OptionRow $RadInstall 18u 30u "Instalar ${PRODUCT} ${VERSION}" "Instalación nueva en este equipo. No disponible si ya está instalado."
  !insertmacro OptionRow $RadUpdate 50u 62u "Actualizar a ${VERSION}" "Respalda la base de datos, instala la versión nueva y regresa sola a la anterior si no responde."
  !insertmacro OptionRow $RadRepair 82u 94u "Reparar" "Vuelve a copiar el programa y a registrar el servicio, el firewall y los accesos directos. No toca tus datos."
  !insertmacro OptionRow $RadUninstall 114u 126u "Desinstalar" "Quita el servicio y el programa. Preguntará si conservas o borras los datos."
  ${If} $InstalledVersion == ""
    EnableWindow $RadUpdate 0
    EnableWindow $RadRepair 0
    EnableWindow $RadUninstall 0
    ${NSD_Check} $RadInstall
  ${Else}
    EnableWindow $RadInstall 0
    ${If} $InstalledVersion == "${VERSION}"
      EnableWindow $RadUpdate 0
      ${NSD_Check} $RadRepair
    ${Else}
      ${NSD_Check} $RadUpdate
    ${EndIf}
  ${EndIf}
  nsDialogs::Show
FunctionEnd

Function MaintenancePageLeave
  ${NSD_GetState} $RadUninstall $0
  ${If} $0 == ${BST_CHECKED}
    InitPluginsDir
    WriteUninstaller "$PLUGINSDIR\caneit-uninstall.exe"
    HideWindow
    ExecWait '"$PLUGINSDIR\caneit-uninstall.exe" _?=$INSTDIR' $1
    ${If} $1 == "0"
      MessageBox MB_ICONINFORMATION "${PRODUCT} se desinstaló." /SD IDOK
      Quit
    ${EndIf}
    BringToFront
    Abort
  ${EndIf}
  ${NSD_GetState} $RadRepair $0
  ${If} $0 == ${BST_CHECKED}
    StrCpy $Mode "repair"
  ${Else}
    ${NSD_GetState} $RadUpdate $0
    ${If} $0 == ${BST_CHECKED}
      StrCpy $Mode "update"
    ${Else}
      StrCpy $Mode "install"
    ${EndIf}
  ${EndIf}
  ${If} $Mode == "install"
    StrCpy $IsUpdate "0"
  ${Else}
    StrCpy $IsUpdate "1"
  ${EndIf}
  Call SetFinishTexts
FunctionEnd

Function PortPage
  ${If} $IsUpdate == "1"
    Abort
  ${EndIf}
  !insertmacro MUI_HEADER_TEXT "Puerto del portal web" "Dirección en la que equipos y celulares de la red local abrirán CANE-IT."
  nsDialogs::Create 1018
  Pop $0
  ${NSD_CreateLabel} 0 0 100% 36u "El portal usará HTTPS en este puerto. Si BioStar X está instalado en este mismo servidor, deja 8443: BioStar X suele ocupar el 443.$\r$\nSe abrirá el puerto en el Firewall de Windows solo para redes de dominio y privadas."
  Pop $0
  ${NSD_CreateLabel} 0 46u 60u 12u "Puerto HTTPS:"
  Pop $0
  ${NSD_CreateNumber} 62u 44u 50u 13u "$Port"
  Pop $PortField
  ${NSD_CreateLabel} 0 70u 100% 24u "Podrás cambiarlo después en Servicios y configuración → HTTPS y acceso remoto."
  Pop $0
  nsDialogs::Show
FunctionEnd

Function PortPageLeave
  ${NSD_GetText} $PortField $0
  ${If} $0 < 1
  ${OrIf} $0 > 65535
  ${OrIf} $0 == ${LOCAL_HTTP_PORT}
    MessageBox MB_ICONEXCLAMATION "Escribe un puerto entre 1 y 65535 (distinto de ${LOCAL_HTTP_PORT})."
    Abort
  ${EndIf}
  StrCpy $Port $0
FunctionEnd

Function OpenPanel
  ${If} $IsUpdate == "1"
    ExecShell "open" "https://localhost:$Port/"
  ${Else}
    ExecShell "open" "https://localhost:$Port/setup"
  ${EndIf}
FunctionEnd

Function StopAll
  DetailPrint "Deteniendo el servicio ${SERVICE}…"
  ${If} ${FileExists} "$INSTDIR\runtime\caneit-hub.exe"
    !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\caneit_svcctl.py" stop ${SERVICE}'
  ${Else}
    !insertmacro Hidden 'sc.exe stop ${SERVICE}'
    Sleep 4000
  ${EndIf}
  !insertmacro Hidden 'taskkill.exe /F /IM caneit-tray.exe'
  !insertmacro Hidden 'taskkill.exe /F /IM caneit-manager.exe'
  Sleep 1500
FunctionEnd

Function WriteServiceConf
  CreateDirectory "$INSTDIR\bin\services"
  FileOpen $9 "$INSTDIR\bin\services\${SERVICE}.conf" w
  FileWrite $9 "# Generado por el instalador de ${PRODUCT} ${VERSION}$\r$\n"
  FileWrite $9 "exe=$INSTDIR\runtime\caneit-hub.exe$\r$\n"
  FileWrite $9 'args=-E -s -X utf8 "$INSTDIR\app\caneit_server.py"$\r$\n'
  FileWrite $9 "cwd=$INSTDIR\app$\r$\n"
  FileWrite $9 "env=CANEIT_DATA_DIR=$DataDir$\r$\n"
  FileWrite $9 "env=CANEIT_INSTALL_DIR=$INSTDIR$\r$\n"
  FileWrite $9 "stopfile=$DataDir\runtime\stop.request$\r$\n"
  FileWrite $9 "log=$DataDir\logs\service.log$\r$\n"
  FileClose $9
FunctionEnd

; ------------------------------------------------------------------ install
Section "CANE-IT Attendance Hub" SecMain
  SectionIn RO
  SetShellVarContext all
  SetRegView 64
  !insertmacro SetEnv "CANEIT_DATA_DIR" "$DataDir"
  !insertmacro SetEnv "CANEIT_INSTALL_DIR" "$INSTDIR"
  !insertmacro SetEnv "PYTHONUTF8" "1"

  ${If} $IsUpdate == "1"
    Call StopAll
    DetailPrint "Respaldando la base de datos antes de continuar…"
    !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\scripts\update_guard.py" backup'
    RMDir /r "$INSTDIR\app.prev"
    RMDir /r "$INSTDIR\runtime.prev"
    Rename "$INSTDIR\app" "$INSTDIR\app.prev"
    Rename "$INSTDIR\runtime" "$INSTDIR\runtime.prev"
    ${If} ${FileExists} "$INSTDIR\runtime\*.*"
      ; files still locked: wait and retry once
      Sleep 5000
      Rename "$INSTDIR\runtime" "$INSTDIR\runtime.prev"
    ${EndIf}
  ${EndIf}

  DetailPrint "Copiando programa…"
  SetOutPath "$INSTDIR"
  File "assets\caneit.ico"
  File "assets\caneit.png"
  File "${STAGE}\Guia-de-instalacion.pdf"
  File "LICENCIA.txt"
  SetOutPath "$INSTDIR\bin"
  File "${STAGE}\bin\caneit-svc.exe"
  Delete "$INSTDIR\bin\caneit-manager.exe" ; 0.6.1: replaced by the signed Python launcher
  SetOutPath "$INSTDIR\runtime"
  File /r "${STAGE}\runtime\*.*"
  SetOutPath "$INSTDIR\app"
  File /r "${STAGE}\app\*.*"
  SetOutPath "$INSTDIR"
  ${IfNot} ${FileExists} "$INSTDIR\bin\caneit-svc.exe"
  ${OrIfNot} ${FileExists} "$INSTDIR\runtime\caneit-hub.exe"
    MessageBox MB_ICONSTOP "Faltan archivos del programa después de copiarlos.$\r$\nCasi siempre es el antivirus: revisa «Seguridad de Windows → Protección contra virus y amenazas → Historial de protección», permite los archivos de $INSTDIR y vuelve a ejecutar el instalador." /SD IDOK
  ${EndIf}

  DetailPrint "Preparando la carpeta de datos $DataDir…"
  CreateDirectory "$DataDir\config"
  CreateDirectory "$DataDir\logs"
  CreateDirectory "$DataDir\runtime"
  CreateDirectory "$DataDir\backups"
  CreateDirectory "$DataDir\security"
  CreateDirectory "$DataDir\updates"
  ${IfNot} ${FileExists} "$DataDir\config\caneit.env"
    FileOpen $9 "$DataDir\config\caneit.env" w
    FileWrite $9 "# Valores de arranque. Todo lo demas se configura en el portal web.$\r$\n"
    FileWrite $9 "APP_ENV=production$\r$\n"
    FileWrite $9 "HTTPS_PORT=$Port$\r$\n"
    FileWrite $9 "LOCAL_HTTP_PORT=${LOCAL_HTTP_PORT}$\r$\n"
    FileClose $9
  ${EndIf}
  ; Solo SYSTEM y Administradores leen la base, llaves y configuración; Usuarios ven estado y bitácoras.
  !insertmacro Hidden 'icacls.exe "$DataDir" /inheritance:r /grant:r *S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F *S-1-5-32-545:RX /C /Q'
  !insertmacro Hidden 'icacls.exe "$DataDir\runtime" /grant *S-1-5-32-545:(OI)(CI)RX /C /Q'
  ; 0.9.1: the logs (addresses, user names) are for administrators only; the tray opens them in the panel
  !insertmacro Hidden 'icacls.exe "$DataDir\logs" /remove:g *S-1-5-32-545 /T /C /Q'

  DetailPrint "Registrando el servicio de Windows…"
  Call WriteServiceConf
  nsExec::ExecToLog 'sc.exe query ${SERVICE}'
  Pop $0
  ${If} $0 == "1060"
    !insertmacro Hidden 'sc.exe create ${SERVICE} binPath= "\"$INSTDIR\bin\caneit-svc.exe\" ${SERVICE}" start= auto DisplayName= "${PRODUCT}"'
  ${Else}
    !insertmacro Hidden 'sc.exe config ${SERVICE} binPath= "\"$INSTDIR\bin\caneit-svc.exe\" ${SERVICE}" start= auto DisplayName= "${PRODUCT}"'
  ${EndIf}
  !insertmacro Hidden 'sc.exe description ${SERVICE} "Portal web, API móvil e integración con BioStar X de CANE-IT."'
  !insertmacro Hidden 'sc.exe failure ${SERVICE} reset= 86400 actions= restart/5000/restart/15000/restart/60000'
  !insertmacro Hidden 'sc.exe failureflag ${SERVICE} 1'

  DetailPrint "Abriendo el puerto $Port en el Firewall de Windows…"
  !insertmacro Hidden 'netsh.exe advfirewall firewall delete rule name="${FIREWALL_RULE}"'
  !insertmacro Hidden 'netsh.exe advfirewall firewall add rule name="${FIREWALL_RULE}" dir=in action=allow protocol=TCP localport=$Port profile=domain,private'

  DetailPrint "Iniciando ${PRODUCT}…"
  !insertmacro Hidden 'sc.exe start ${SERVICE}'

  ; Accesos directos, icono de bandeja y registro en «Aplicaciones instaladas»
  CreateDirectory "$SMPROGRAMS\CANE-IT"
  WriteINIStr "$INSTDIR\Panel CANE-IT.url" "InternetShortcut" "URL" "https://localhost:$Port/"
  WriteINIStr "$INSTDIR\Panel CANE-IT.url" "InternetShortcut" "IconFile" "$INSTDIR\caneit.ico"
  WriteINIStr "$INSTDIR\Panel CANE-IT.url" "InternetShortcut" "IconIndex" "0"
  CreateShortcut "$SMPROGRAMS\CANE-IT\Panel de CANE-IT Attendance Hub.lnk" "$INSTDIR\Panel CANE-IT.url" "" "$INSTDIR\caneit.ico"
  CreateShortcut "$DESKTOP\CANE-IT Attendance Hub.lnk" "$INSTDIR\Panel CANE-IT.url" "" "$INSTDIR\caneit.ico"
  CreateShortcut "$SMPROGRAMS\CANE-IT\Administrador de servicios CANE-IT.lnk" "$INSTDIR\runtime\caneit-tray.exe" '-E -s "$INSTDIR\app\caneit_manager.pyw"' "$INSTDIR\caneit.ico"
  CreateShortcut "$DESKTOP\Administrador de servicios CANE-IT.lnk" "$INSTDIR\runtime\caneit-tray.exe" '-E -s "$INSTDIR\app\caneit_manager.pyw"' "$INSTDIR\caneit.ico"
  CreateShortcut "$SMPROGRAMS\CANE-IT\Diagnóstico de CANE-IT.lnk" "$INSTDIR\runtime\caneit-tray.exe" '-E -s "$INSTDIR\app\caneit_diagnostico.pyw"' "$INSTDIR\caneit.ico"
  CreateShortcut "$SMPROGRAMS\CANE-IT\Icono de estado CANE-IT.lnk" "$INSTDIR\runtime\caneit-tray.exe" '-E -s "$INSTDIR\app\caneit_tray.pyw"' "$INSTDIR\caneit.ico"
  CreateShortcut "$SMPROGRAMS\CANE-IT\Guía de instalación.lnk" "$INSTDIR\Guia-de-instalacion.pdf"
  CreateShortcut "$SMPROGRAMS\CANE-IT\Desinstalar CANE-IT Attendance Hub.lnk" "$INSTDIR\Uninstall.exe" "" "$INSTDIR\caneit.ico"
  WriteRegStr HKLM "${RUN_KEY}" "CANE-IT Attendance Hub" '"$INSTDIR\runtime\caneit-tray.exe" -E -s "$INSTDIR\app\caneit_tray.pyw"'

  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKLM "${UNINST_KEY}" "DisplayName" "${PRODUCT}"
  WriteRegStr HKLM "${UNINST_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${UNINST_KEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr HKLM "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\caneit.ico"
  WriteRegStr HKLM "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${UNINST_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKLM "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegStr HKLM "${UNINST_KEY}" "URLInfoAbout" "https://localhost:$Port/"
  WriteRegDWORD HKLM "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKLM "${UNINST_KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  WriteRegDWORD HKLM "${UNINST_KEY}" "EstimatedSize" $0

  DetailPrint "Comprobando que ${PRODUCT} ${VERSION} responda (hasta 2 minutos)…"
  nsExec::ExecToLog '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\scripts\update_guard.py" wait --version ${VERSION} --timeout 150'
  Pop $GuardResult

  ${If} $Mode == "repair"
    RMDir /r "$INSTDIR\app.prev"
    RMDir /r "$INSTDIR\runtime.prev"
    ${If} $GuardResult == "0"
      !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\scripts\update_guard.py" report success "Reparado (${VERSION})."'
    ${Else}
      MessageBox MB_ICONEXCLAMATION "La reparación terminó pero el servicio todavía no responde.$\r$\nAbre «Diagnóstico de CANE-IT» en el menú Inicio: guarda en tu escritorio un archivo para soporte." /SD IDOK
    ${EndIf}
  ${ElseIf} $IsUpdate == "1"
    ${If} $GuardResult == "0"
      RMDir /r "$INSTDIR\app.prev"
      RMDir /r "$INSTDIR\runtime.prev"
      !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\scripts\update_guard.py" report success "Actualizado a ${VERSION}."'
    ${Else}
      DetailPrint "La versión nueva no respondió: regresando a la versión anterior…"
      !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\caneit_svcctl.py" stop ${SERVICE}'
      Sleep 2000
      RMDir /r "$INSTDIR\app"
      RMDir /r "$INSTDIR\runtime"
      Rename "$INSTDIR\app.prev" "$INSTDIR\app"
      Rename "$INSTDIR\runtime.prev" "$INSTDIR\runtime"
      !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\scripts\update_guard.py" restore'
      !insertmacro Hidden 'sc.exe start ${SERVICE}'
      ReadRegStr $1 HKLM "${UNINST_KEY}" "DisplayVersion"
      !insertmacro Hidden '"$INSTDIR\runtime\caneit-hub.exe" -E -s "$INSTDIR\app\scripts\update_guard.py" report rolled_back "La versión ${VERSION} no respondió; se restauró la versión anterior y su base de datos."'
      MessageBox MB_ICONEXCLAMATION "La versión ${VERSION} no respondió y se restauró automáticamente la versión anterior con su base de datos.$\r$\nRevisa $DataDir\logs\service.log." /SD IDOK
    ${EndIf}
  ${ElseIf} $GuardResult != "0"
    MessageBox MB_ICONEXCLAMATION "El servicio se instaló pero todavía no responde.$\r$\nSi el panel no abre en unos minutos, abre «Diagnóstico de CANE-IT» en el menú Inicio: guarda en tu escritorio un archivo para soporte." /SD IDOK
  ${EndIf}

  ${IfNot} ${Silent}
    Exec '"$INSTDIR\runtime\caneit-tray.exe" -E -s "$INSTDIR\app\caneit_tray.pyw"'
  ${EndIf}
SectionEnd

; ------------------------------------------------------------------ uninstall
Var KeepData

Function un.onInit
  SetShellVarContext all
  SetRegView 64
  StrCpy $DataDir "$APPDATA\CANE-IT\AttendanceHub"
  StrCpy $KeepData "1"
  MessageBox MB_YESNOCANCEL|MB_ICONQUESTION "¿Conservar la base de datos, los respaldos y la configuración?$\r$\n$\r$\nSí: se conservan en $DataDir para reinstalar después sin perder información (recomendado).$\r$\nNo: se borra todo de forma permanente." /SD IDYES IDYES keep IDNO wipe
  Abort
  wipe:
    MessageBox MB_YESNO|MB_ICONEXCLAMATION "Se borrarán de forma permanente todas las checadas, respaldos y licencias de este servidor. ¿Continuar?" /SD IDNO IDYES +2
    Abort
    StrCpy $KeepData "0"
  keep:
FunctionEnd

Section "Uninstall"
  SetShellVarContext all
  SetRegView 64
  DetailPrint "Deteniendo y eliminando el servicio…"
  !insertmacro Hidden 'sc.exe stop ${SERVICE}'
  Sleep 5000
  !insertmacro Hidden 'sc.exe delete ${SERVICE}'
  !insertmacro Hidden 'taskkill.exe /F /IM caneit-tray.exe'
  ${If} ${FileExists} "$DataDir\bin\cloudflared.exe"
    DetailPrint "Quitando el servicio de Cloudflare Tunnel…"
    !insertmacro Hidden '"$DataDir\bin\cloudflared.exe" service uninstall'
  ${EndIf}
  !insertmacro Hidden 'netsh.exe advfirewall firewall delete rule name="${FIREWALL_RULE}"'
  DeleteRegValue HKLM "${RUN_KEY}" "CANE-IT Attendance Hub"
  RMDir /r "$SMPROGRAMS\CANE-IT"
  Delete "$DESKTOP\CANE-IT Attendance Hub.lnk"
  Delete "$DESKTOP\Administrador de servicios CANE-IT.lnk"
  DeleteRegKey HKLM "${UNINST_KEY}"
  Sleep 1000
  RMDir /r "$INSTDIR"
  RMDir "$PROGRAMFILES64\CANE-IT"
  ${If} $KeepData == "0"
    ; 0.9.1: the server stops trusting its local certificate authority (serial written by the service, ASCII hex)
    ${If} ${FileExists} "$DataDir\security\tls\caneit-ca.serial"
      FileOpen $0 "$DataDir\security\tls\caneit-ca.serial" r
      FileRead $0 $1
      FileClose $0
      ${If} $1 != ""
        !insertmacro Hidden 'certutil.exe -delstore Root $1'
      ${EndIf}
    ${EndIf}
    RMDir /r "$DataDir"
    RMDir "$APPDATA\CANE-IT"
  ${Else}
    DetailPrint "Datos conservados en $DataDir"
  ${EndIf}
SectionEnd
