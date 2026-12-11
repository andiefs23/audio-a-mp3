Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!ifndef VERSION
 !error "Falta VERSION"
!endif
!ifndef OUTPUT_FILE
 !error "Falta OUTPUT_FILE"
!endif
!ifndef PUBLIC_KEY_FILE
 !ifndef PRESERVE_UPDATE_KEY
  !error "Falta PUBLIC_KEY_FILE"
 !endif
!endif
Name "Àudio a MP3"
OutFile "${OUTPUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\AudioWhatsAppMp3"
InstallDirRegKey HKCU "Software\AudioWhatsAppMp3" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "Àudio a MP3"
VIProductVersion "${VERSION}.0"
VIAddVersionKey /LANG=1027 "ProductName" "Àudio a MP3"
VIAddVersionKey /LANG=1027 "FileDescription" "Instal·lador d’Àudio a MP3"
VIAddVersionKey /LANG=1027 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1027 "LegalCopyright" "Andie Franco · 2026"
!define MUI_ICON "payload\App.ico"
!define MUI_UNICON "payload\App.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\AudioMp3.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Obre l’aplicació"
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfUpdate
!insertmacro MUI_PAGE_WELCOME
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfUpdate
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfUpdate
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Catalan"
Var IsUpdate
Function SkipIfUpdate
 StrCmp $IsUpdate "1" 0 +2
 Abort
FunctionEnd
Function .onInit
 ${GetParameters} $0
 ClearErrors
 ${GetOptions} $0 "/UPDATE" $1
 IfErrors normal
 StrCpy $IsUpdate "1"
 ; WinSparkle starts the installer before asking the old app to quit.
 ; Wait for its window to disappear before replacing any binaries.
 StrCpy $2 0
 wait_app:
 System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\AudioMp3AppRunning") p.r3'
 StrCmp $3 0 check_window
 System::Call 'kernel32::CloseHandle(p r3)'
 Goto still_running
 check_window:
 FindWindow $0 "WhatsAppMp3Window"
 StrCmp $0 0 done
 still_running:
 IntCmp $2 300 timeout timeout_step timeout
 timeout_step:
 Sleep 100
 IntOp $2 $2 + 1
 Goto wait_app
 timeout:
 MessageBox MB_OK|MB_ICONEXCLAMATION "L’app encara està oberta. Tanca-la i torna a comprovar les actualitzacions."
 Abort
 normal:
 System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\AudioMp3AppRunning") p.r3'
 StrCmp $3 0 normal_window
 System::Call 'kernel32::CloseHandle(p r3)'
 Goto normal_open
 normal_window:
 FindWindow $0 "WhatsAppMp3Window"
 StrCmp $0 0 done
 normal_open:
 MessageBox MB_OK|MB_ICONEXCLAMATION "Tanca Àudio a MP3 abans d’instal·lar aquesta versió."
 Abort
 done:
FunctionEnd
Function .onInstSuccess
 StrCmp $IsUpdate "1" 0 done
 Exec '"$INSTDIR\AudioMp3.exe"'
 done:
FunctionEnd
Section
 SetShellVarContext current
 SetOverwrite on
 SetOutPath "$INSTDIR"
 File /r "payload\*"
 !ifdef PUBLIC_KEY_FILE
  File /oname=UpdatePublicKey.ini "${PUBLIC_KEY_FILE}"
 !endif
 Delete "$INSTDIR\AudioWhatsApp.exe"
 WriteUninstaller "$INSTDIR\Desinstalla.exe"
 WriteRegStr HKCU "Software\AudioWhatsAppMp3" "InstallDir" "$INSTDIR"
 Delete "$DESKTOP\Àudio a MP3.lnk"
 Delete "$SMPROGRAMS\Àudio a MP3\Àudio a MP3.lnk"
 Delete "$DESKTOP\Àudio de WhatsApp a Mp3.lnk"
 Delete "$SMPROGRAMS\Àudio de WhatsApp a Mp3\Àudio de WhatsApp a Mp3.lnk"
 RMDir "$SMPROGRAMS\Àudio de WhatsApp a Mp3"
 CreateDirectory "$SMPROGRAMS\Àudio a MP3"
 CreateShortcut "$SMPROGRAMS\Àudio a MP3\Àudio a MP3.lnk" "$INSTDIR\AudioMp3.exe" "" "$INSTDIR\App.ico" 0
 CreateShortcut "$DESKTOP\Àudio a MP3.lnk" "$INSTDIR\AudioMp3.exe" "" "$INSTDIR\App.ico" 0
 System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "DisplayName" "Àudio a MP3"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "UninstallString" '$\"$INSTDIR\Desinstalla.exe$\"'
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "InstallLocation" "$INSTDIR"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "DisplayIcon" "$INSTDIR\App.ico"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "DisplayVersion" "${VERSION}"
 WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "NoModify" 1
 WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3" "NoRepair" 1
SectionEnd
Section "Uninstall"
 FindWindow $0 "WhatsAppMp3Window"
 StrCmp $0 0 unclosed
 MessageBox MB_OK|MB_ICONEXCLAMATION "Tanca Àudio a MP3 abans de desinstal·lar-la."
 Abort
 unclosed:
 SetShellVarContext current
 Delete "$DESKTOP\Àudio a MP3.lnk"
 Delete "$SMPROGRAMS\Àudio a MP3\Àudio a MP3.lnk"
 RMDir "$SMPROGRAMS\Àudio a MP3"
 Delete "$INSTDIR\AudioMp3.exe"
 Delete "$INSTDIR\AudioWhatsApp.exe"
 Delete "$INSTDIR\WinSparkle.dll"
 Delete "$INSTDIR\App.ico"
 Delete "$INSTDIR\AudioMp3-4.1.ico"
 Delete "$INSTDIR\UpdatePublicKey.ini"
 Delete "$INSTDIR\version.json"
 Delete "$INSTDIR\ffmpeg.exe"
 Delete "$INSTDIR\LLEGEIX-ME.txt"
 RMDir /r "$INSTDIR\network"
 RMDir /r "$INSTDIR\licenses"
 RMDir /r "$INSTDIR\source"
 Delete "$INSTDIR\Desinstalla.exe"
 RMDir "$INSTDIR"
 DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\AudioWhatsAppMp3"
 DeleteRegValue HKCU "Software\AudioWhatsAppMp3" "InstallDir"
 ; Instagram sessions and publisher keys are deliberately retained.
SectionEnd
