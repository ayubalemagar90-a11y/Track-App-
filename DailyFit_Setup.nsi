Unicode true
!include "MUI2.nsh"

!define PRODUCT_NAME "DailyFit"
!include /nonfatal "release_version.nsh"
!ifndef PRODUCT_VERSION
  !define PRODUCT_VERSION "0.3.0"
!endif
!define PRODUCT_PUBLISHER "DailyFit"
!define PRODUCT_EXE "DailyFit.exe"
!define PRODUCT_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\DailyFit"

Name "${PRODUCT_NAME} ${PRODUCT_VERSION}"
OutFile "dist\DailyFit_Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\DailyFit"
InstallDirRegKey HKCU "Software\DailyFit" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma

!define MUI_ABORTWARNING
!define MUI_ICON "DailyFit.ico"
!define MUI_UNICON "DailyFit.ico"
!define MUI_WELCOMEPAGE_TITLE "Welcome to DailyFit Setup"
!define MUI_WELCOMEPAGE_TEXT "Install DailyFit as a Windows app. Your personal app data stays in your local Windows profile."
!define MUI_FINISHPAGE_RUN "$INSTDIR\DailyFit.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Launch DailyFit"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Function .onInit
  SetShellVarContext current
FunctionEnd

Section "DailyFit application (required)" SEC_APP
  SectionIn RO
  SetOutPath "$INSTDIR"
  File "dist\DailyFit.exe"
  File "THIRD_PARTY_NOTICES.md"
  File "COPYING.LGPL"
  File "PILLOW-LICENSE.txt"
  CreateDirectory "$SMPROGRAMS\DailyFit"
  CreateShortcut "$SMPROGRAMS\DailyFit\DailyFit.lnk" "$INSTDIR\DailyFit.exe" "" "$INSTDIR\DailyFit.exe" 0
  CreateShortcut "$SMPROGRAMS\DailyFit\Uninstall DailyFit.lnk" "$INSTDIR\Uninstall.exe"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "Software\DailyFit" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayName" "DailyFit"
  WriteRegStr HKCU "${PRODUCT_KEY}" "DisplayVersion" "${PRODUCT_VERSION}"
  WriteRegStr HKCU "${PRODUCT_KEY}" "Publisher" "${PRODUCT_PUBLISHER}"
  WriteRegStr HKCU "${PRODUCT_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${PRODUCT_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${PRODUCT_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${PRODUCT_KEY}" "NoRepair" 0
SectionEnd

Section /o "Create a desktop shortcut" SEC_DESKTOP
  CreateShortcut "$DESKTOP\DailyFit.lnk" "$INSTDIR\DailyFit.exe" "" "$INSTDIR\DailyFit.exe" 0
SectionEnd

LangString DESC_SEC_APP ${LANG_ENGLISH} "Install or update DailyFit for your Windows account. Existing settings and history are preserved."
LangString DESC_SEC_DESKTOP ${LANG_ENGLISH} "Add a DailyFit shortcut to your desktop."
!insertmacro MUI_FUNCTION_DESCRIPTION_BEGIN
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_APP} $(DESC_SEC_APP)
  !insertmacro MUI_DESCRIPTION_TEXT ${SEC_DESKTOP} $(DESC_SEC_DESKTOP)
!insertmacro MUI_FUNCTION_DESCRIPTION_END

Var KeepUserData
Function un.onInit
  SetShellVarContext current
  StrCpy $KeepUserData "yes"
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON1 "Keep your DailyFit settings, notes, timetable, and history on this PC?" IDYES keep_data
  StrCpy $KeepUserData "no"
  keep_data:
FunctionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$DESKTOP\DailyFit.lnk"
  Delete "$SMPROGRAMS\DailyFit\DailyFit.lnk"
  Delete "$SMPROGRAMS\DailyFit\Uninstall DailyFit.lnk"
  RMDir "$SMPROGRAMS\DailyFit"
  DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Run" "DailyFit"
  DeleteRegKey HKCU "${PRODUCT_KEY}"
  DeleteRegKey HKCU "Software\DailyFit"
  RMDir /r "$INSTDIR"
  StrCmp $KeepUserData "yes" done
  RMDir /r "$LOCALAPPDATA\DailyFit"
  done:
SectionEnd
