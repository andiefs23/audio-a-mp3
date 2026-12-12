Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!ifndef VERSION
 !error "Falta VERSION"
!endif
!ifndef OUTPUT_FILE
 !error "Falta OUTPUT_FILE"
!endif
!ifndef DIST_DIR
 !error "Falta DIST_DIR"
!endif

Name "El Baixador"
OutFile "${OUTPUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\ElBaixador"
InstallDirRegKey HKCU "Software\ElBaixador" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "El Baixador"

VIProductVersion "${VERSION}.0.0"
VIAddVersionKey /LANG=1027 "ProductName" "El Baixador"
VIAddVersionKey /LANG=1027 "FileDescription" "Instal·lador d’El Baixador"
VIAddVersionKey /LANG=1027 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1027 "LegalCopyright" "Andie Franco 2026"

!define MUI_ICON "payload\App.ico"
!define MUI_UNICON "payload\App.ico"
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\ElBaixador.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Obre El Baixador"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "Catalan"

Function .onInit
 System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\ElBaixadorAppRunning") p.r3'
 StrCmp $3 0 done
 System::Call 'kernel32::CloseHandle(p r3)'
 IfSilent silent_abort
 MessageBox MB_OK|MB_ICONEXCLAMATION "Tanca El Baixador abans d’instal·lar aquesta versió."
 silent_abort:
 Abort
 done:
FunctionEnd

Section "El Baixador"
 SetShellVarContext current
 SetOverwrite on
 SetOutPath "$INSTDIR"
 File /r "${DIST_DIR}\*"
 WriteUninstaller "$INSTDIR\Desinstalla.exe"
 WriteRegStr HKCU "Software\ElBaixador" "InstallDir" "$INSTDIR"

 CreateDirectory "$SMPROGRAMS\El Baixador"
 CreateShortcut "$SMPROGRAMS\El Baixador\El Baixador.lnk" "$INSTDIR\ElBaixador.exe" "" "$INSTDIR\_internal\App.ico" 0
 CreateShortcut "$DESKTOP\El Baixador.lnk" "$INSTDIR\ElBaixador.exe" "" "$INSTDIR\_internal\App.ico" 0
 System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'

 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "DisplayName" "El Baixador"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "UninstallString" '$\"$INSTDIR\Desinstalla.exe$\"'
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "InstallLocation" "$INSTDIR"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "DisplayIcon" "$INSTDIR\ElBaixador.exe"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "DisplayVersion" "${VERSION}"
 WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "Publisher" "Andie Franco"
 WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "NoModify" 1
 WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "NoRepair" 1
SectionEnd

Section "Uninstall"
 System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\ElBaixadorAppRunning") p.r3'
 StrCmp $3 0 unclosed
 System::Call 'kernel32::CloseHandle(p r3)'
 IfSilent un_silent_abort
 MessageBox MB_OK|MB_ICONEXCLAMATION "Tanca El Baixador abans de desinstal·lar-la."
 un_silent_abort:
 Abort
 unclosed:
 SetShellVarContext current
 Delete "$DESKTOP\El Baixador.lnk"
 Delete "$SMPROGRAMS\El Baixador\El Baixador.lnk"
 RMDir "$SMPROGRAMS\El Baixador"
 RMDir /r "$INSTDIR\_internal"
 Delete "$INSTDIR\ElBaixador.exe"
 Delete "$INSTDIR\Desinstalla.exe"
 RMDir "$INSTDIR"
 DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador"
 DeleteRegValue HKCU "Software\ElBaixador" "InstallDir"
SectionEnd
