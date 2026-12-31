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

; The kernel releases this process-owned handle when setup exits.
!macro SingleSetup
 System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\ElBaixadorSetup") p.r4 ?e'
 Pop $5
 StrCmp $4 0 busy
 StrCmp $5 183 0 available
 System::Call 'kernel32::CloseHandle(p r4)'
 busy:
 SetErrorLevel 2
 MessageBox MB_OK|MB_ICONEXCLAMATION "Ja hi ha una instal·lació en curs. Espera que acabi." /SD IDOK
 Abort
 available:
!macroend

Var Updating
Var Stage
Var Replacing

; The application checks this same mutex before opening its first window.
; Hold it throughout the swap, even if a user launches the app after the
; welcome page. Workers and the offline staged self-test do not acquire it.
Var AppGate
!macro HoldApp failure
 System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\ElBaixadorAppRunning") p.r6 ?e'
 Pop $7
 StrCmp $6 0 ${failure}
 StrCmp $7 183 0 acquired
 System::Call 'kernel32::CloseHandle(p r6)'
 Goto ${failure}
 acquired:
 StrCpy $AppGate $6
!macroend

Function ReleaseAppGate
 StrCmp $AppGate "" released
 StrCpy $6 $AppGate
 System::Call 'kernel32::CloseHandle(p r6)'
 StrCpy $AppGate ""
 released:
FunctionEnd

Function un.onInit
 !insertmacro SingleSetup
FunctionEnd

Function .onInit
 !insertmacro SingleSetup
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
 StrCpy $Replacing 0
 ClearErrors
 SetOutPath "$INSTDIR"
 IfErrors failed
 ; Replace only our own registered installation. A user-selected folder may
 ; contain another app, a partial copy or a directory with the same name.
 IfFileExists "$INSTDIR\ElBaixador.exe" existing
 StrCmp $Updating 1 conflict
 IfFileExists "$INSTDIR\Desinstalla.exe" conflict
 IfFileExists "$INSTDIR\_internal" conflict
 Goto stage
 existing:
 ClearErrors
 ReadRegStr $0 HKCU "Software\ElBaixador" "InstallDir"
 IfErrors conflict
 StrCmp $0 "" conflict
 GetFullPathName $0 "$0\ElBaixador.exe"
 IfErrors conflict
 GetFullPathName $1 "$INSTDIR\ElBaixador.exe"
 IfErrors conflict
 StrCmp $0 $1 0 conflict
 IfFileExists "$INSTDIR\Desinstalla.exe" 0 conflict
 ; 4.7.1 introduced VERSION. Earlier official releases used the registered
 ; version, the shared application files and, in 4.7 only, Info.plist.
 IfFileExists "$INSTDIR\_internal\VERSION" identified
 ReadRegStr $2 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "InstallLocation"
 IfErrors conflict
 StrCmp $2 "" conflict
 GetFullPathName $2 "$2\ElBaixador.exe"
 IfErrors conflict
 StrCmp $1 $2 0 conflict
 IfFileExists "$INSTDIR\_internal\App.ico" 0 conflict
 IfFileExists "$INSTDIR\_internal\ui\index.html" 0 conflict
 IfFileExists "$INSTDIR\_internal\network\Download.py" 0 conflict
 ReadRegStr $2 HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\ElBaixador" "DisplayVersion"
 IfErrors conflict
 StrCmp $2 "4.6" identified
 StrCmp $2 "4.7" 0 conflict
 IfFileExists "$INSTDIR\_internal\Info.plist" 0 conflict
 identified:
 System::Call 'kernel32::GetFileAttributesW(w "$INSTDIR\_internal") i.r1'
 IntOp $1 $1 & 0x400
 StrCmp $1 0 0 conflict
 StrCpy $Replacing 1

 stage:
 ; Reserve a private staging directory on the installation volume.
 ClearErrors
 GetTempFileName $Stage "$INSTDIR"
 IfErrors failed
 Delete "$Stage"
 IfErrors failed
 System::Call 'kernel32::CreateDirectoryW(w "$Stage", p 0) i.r0'
 StrCmp $0 0 failed
 ClearErrors
 SetOutPath "$Stage\new"
 IfErrors discard
 File /r "${DIST_DIR}\*"
 IfErrors discard
 WriteUninstaller "$Stage\new\Desinstalla.exe"
 IfErrors discard
 SetOutPath "$INSTDIR"
 IfErrors discard
 ClearErrors
 ExecWait '"$Stage\new\ElBaixador.exe" --self-test --self-test-result "$Stage\checked.json"' $0
 IfErrors discard
 StrCmp $0 0 0 discard
 IfFileExists "$Stage\checked.json" 0 discard

 !insertmacro HoldApp discard
 ; Leave the destination directory and everything outside the three
 ; application paths untouched. Commit the new launcher last.
 ClearErrors
 StrCmp $Replacing 1 0 put_new
 Rename "$INSTDIR\ElBaixador.exe" "$Stage\previous.exe"
 IfErrors discard
 Rename "$INSTDIR\_internal" "$Stage\previous-runtime"
 IfErrors restore_exe
 Rename "$INSTDIR\Desinstalla.exe" "$Stage\previous-uninstaller.exe"
 IfErrors restore_runtime
 put_new:
 Rename "$Stage\new\_internal" "$INSTDIR\_internal"
 IfErrors restore_uninstaller
 Rename "$Stage\new\Desinstalla.exe" "$INSTDIR\Desinstalla.exe"
 IfErrors undo_runtime
 Rename "$Stage\new\ElBaixador.exe" "$INSTDIR\ElBaixador.exe"
 IfErrors undo_uninstaller
 Goto register

 undo_uninstaller:
 Rename "$INSTDIR\Desinstalla.exe" "$Stage\new\Desinstalla.exe"
 IfErrors recovery
 undo_runtime:
 Rename "$INSTDIR\_internal" "$Stage\new\_internal"
 IfErrors recovery
 restore_uninstaller:
 StrCmp $Replacing 1 0 discard
 Rename "$Stage\previous-uninstaller.exe" "$INSTDIR\Desinstalla.exe"
 IfErrors recovery
 restore_runtime:
 Rename "$Stage\previous-runtime" "$INSTDIR\_internal"
 IfErrors recovery
 restore_exe:
 Rename "$Stage\previous.exe" "$INSTDIR\ElBaixador.exe"
 IfErrors recovery
 discard:
 SetOutPath "$INSTDIR"
 RMDir /r "$Stage"
 failed:
 Call ReleaseAppGate
 SetErrorLevel 3
 MessageBox MB_OK|MB_ICONEXCLAMATION "No s’ha pogut instal·lar El Baixador. Tanca l’aplicació i torna-ho a provar." /SD IDOK
 Abort
 conflict:
 SetErrorLevel 3
 MessageBox MB_OK|MB_ICONEXCLAMATION "Aquesta carpeta ja conté una altra instal·lació. Tria una carpeta buida." /SD IDOK
 Abort
 recovery:
 Call ReleaseAppGate
 ; Never delete the only remaining copy if the system refuses a rollback.
 SetErrorLevel 5
 MessageBox MB_OK|MB_ICONEXCLAMATION "No s’ha pogut restaurar la instal·lació. Conserva aquesta carpeta per recuperar-la:$\r$\n$Stage" /SD IDOK
 Abort
 register:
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
 Call ReleaseAppGate
 RMDir /r "$Stage"
 StrCmp $Updating 1 0 finish
 ClearErrors
 Exec '"$INSTDIR\ElBaixador.exe"'
 IfErrors 0 finish
 SetErrorLevel 4
 MessageBox MB_OK|MB_ICONEXCLAMATION "L’actualització ha acabat. Obre El Baixador des del menú Inici." /SD IDOK
 finish:
SectionEnd

Section "Uninstall"
 !insertmacro HoldApp un_busy
 Goto unclosed
 un_busy:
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
 StrCpy $6 $AppGate
 System::Call 'kernel32::CloseHandle(p r6)'
SectionEnd
