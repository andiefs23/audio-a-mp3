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

VIProductVersion "${VERSION}.0"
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

Var Updating
Var Stage

Function .onInit
 ; A normal /S install must never open the application. Only an explicit
 ; handoff from the installed updater may wait for its parent and restart.
 StrCpy $Updating 0
 IfSilent 0 check_mutex
 ${GetParameters} $R0
 ClearErrors
 ${GetOptions} $R0 "/UPDATEPID=" $0
 IfErrors check_mutex
 IntCmp $0 0 silent_abort silent_abort +1
 IfFileExists "$INSTDIR\ElBaixador.exe" 0 silent_abort
 StrCpy $Updating 1
 System::Call 'kernel32::OpenProcess(i 0x100000, i 0, i r0) p.r1'
 StrCmp $1 0 check_mutex
 System::Call 'kernel32::WaitForSingleObject(p r1, i 60000) i.r2'
 System::Call 'kernel32::CloseHandle(p r1)'
 StrCmp $2 0 check_mutex silent_abort
 check_mutex:
 System::Call 'kernel32::OpenMutexW(i 0x100000, i 0, w "Local\ElBaixadorAppRunning") p.r3'
 StrCmp $3 0 done
 System::Call 'kernel32::CloseHandle(p r3)'
 IfSilent silent_abort
 MessageBox MB_OK|MB_ICONEXCLAMATION "Tanca El Baixador abans d’instal·lar aquesta versió."
 silent_abort:
 SetErrorLevel 2
 Abort
 done:
FunctionEnd

Section "El Baixador"
 SetShellVarContext current
 SetOverwrite on
 StrCmp $Updating 1 0 manual
 ; Stage on the installation volume, outside the two paths that get swapped.
 ClearErrors
 GetTempFileName $Stage "$INSTDIR"
 IfErrors failed
 Delete "$Stage"
 CreateDirectory "$Stage"
 IfErrors failed
 SetOutPath "$Stage\new"
 IfErrors failed
 Goto extract
 manual:
 SetOutPath "$INSTDIR"
 extract:
 ClearErrors
 File /r "${DIST_DIR}\*"
 StrCmp $Updating 1 0 register
 IfErrors discard
 SetOutPath "$INSTDIR"
 ClearErrors
 ExecWait '"$Stage\new\ElBaixador.exe" --self-test --self-test-result "$Stage\checked.json"' $0
 IfErrors discard
 StrCmp $0 0 0 discard
 IfFileExists "$Stage\checked.json" 0 discard
 ; Never move or recursively remove the installation directory itself.
 ClearErrors
 Rename "$INSTDIR\ElBaixador.exe" "$Stage\previous.exe"
 IfErrors discard
 Rename "$INSTDIR\_internal" "$Stage\previous-runtime"
 IfErrors restore_exe
 Rename "$Stage\new\_internal" "$INSTDIR\_internal"
 IfErrors restore_runtime
 Rename "$Stage\new\ElBaixador.exe" "$INSTDIR\ElBaixador.exe"
 IfErrors undo_runtime
 Goto register

 undo_runtime:
 Rename "$INSTDIR\_internal" "$Stage\new\_internal"
 IfErrors failed
 restore_runtime:
 Rename "$Stage\previous-runtime" "$INSTDIR\_internal"
 IfErrors failed
 restore_exe:
 Rename "$Stage\previous.exe" "$INSTDIR\ElBaixador.exe"
 IfErrors failed
 discard:
 SetOutPath "$INSTDIR"
 RMDir /r "$Stage"
 failed:
 SetErrorLevel 3
 MessageBox MB_OK|MB_ICONEXCLAMATION "No s’ha pogut completar l’actualització. Torna a obrir El Baixador o descarrega l’instal·lador des d’itsandie.com."
 Abort
 register:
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
 StrCmp $Updating 1 0 finish
 RMDir /r "$Stage"
 ClearErrors
 Exec '"$INSTDIR\ElBaixador.exe"'
 IfErrors 0 finish
 SetErrorLevel 4
 MessageBox MB_OK|MB_ICONEXCLAMATION "L’actualització ha acabat. Obre El Baixador des del menú Inici."
 finish:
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
