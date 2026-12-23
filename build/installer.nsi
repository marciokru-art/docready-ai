Unicode true
!include "MUI2.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!ifndef PAYLOAD
  !define PAYLOAD "payload"
!endif
!ifndef OUTPUT
  !define OUTPUT "DocReady-AI-2.1.1-Setup-x64.exe"
!endif
!define PRODUCT "DocReady AI"
!define APPID "PDFMarkdownOCR"
Name "${PRODUCT} 2.1.1"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\PDFMarkdownOCR"
RequestExecutionLevel user
SetCompressor /SOLID lzma
SetCompressorDictSize 32
BrandingText "DocReady AI • OCR local em português"
VIProductVersion "2.1.1.0"
VIAddVersionKey /LANG=1046 "ProductName" "${PRODUCT}"
VIAddVersionKey /LANG=1046 "FileDescription" "Instalador DocReady AI com OCR"
VIAddVersionKey /LANG=1046 "FileVersion" "2.1.1"
VIAddVersionKey /LANG=1046 "ProductVersion" "2.1.1"
VIAddVersionKey /LANG=1046 "LegalCopyright" "2026 Manus AI — MIT e licenças dos componentes"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "DocReady AI com OCR"
!define MUI_WELCOMEPAGE_TEXT "Converta PDFs e imagens de documentos em arquivos Markdown com OCR em português.$\r$\n$\r$\nO reconhecimento ocorre no seu computador. Python, PDFium e Tesseract estão incluídos; não é necessário baixá-los separadamente.$\r$\n$\r$\nCompatível com Windows 10/11, 64 bits. O texto reconhecido pode precisar de conferência."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "${PAYLOAD}\LICENSE.txt"
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\DocReadyAI.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Abrir o aplicativo"
!define MUI_FINISHPAGE_SHOWREADME "$INSTDIR\docs\GUIA-DE-USO.md"
!define MUI_FINISHPAGE_SHOWREADME_TEXT "Ler o guia de uso"
!define MUI_FINISHPAGE_SHOWREADME_NOTCHECKED
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_UNPAGE_FINISH
!insertmacro MUI_LANGUAGE "PortugueseBR"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "Este instalador requer Windows de 64 bits."
    Abort
  ${EndIf}
  ${IfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "Este aplicativo requer Windows 10 ou Windows 11."
    Abort
  ${EndIf}
  SetShellVarContext current
FunctionEnd

Section "Aplicativo" SEC_MAIN
  SetOutPath "$INSTDIR"
  File /r "${PAYLOAD}\*.*"
  Delete "$INSTDIR\PDFMarkdownOCR.exe"
  Delete "$DESKTOP\PDF para Markdown OCR.lnk"
  Delete "$SMPROGRAMS\PDF para Markdown OCR\PDF para Markdown OCR.lnk"
  Delete "$SMPROGRAMS\PDF para Markdown OCR\Desinstalar.lnk"
  RMDir "$SMPROGRAMS\PDF para Markdown OCR"
  WriteUninstaller "$INSTDIR\Desinstalar.exe"
  CreateDirectory "$SMPROGRAMS\${PRODUCT}"
  CreateShortcut "$SMPROGRAMS\${PRODUCT}\${PRODUCT}.lnk" "$INSTDIR\DocReadyAI.exe" "" "$INSTDIR\DocReadyAI.exe" 0
  CreateShortcut "$SMPROGRAMS\${PRODUCT}\Desinstalar.lnk" "$INSTDIR\Desinstalar.exe"
  CreateShortcut "$DESKTOP\${PRODUCT}.lnk" "$INSTDIR\DocReadyAI.exe" "" "$INSTDIR\DocReadyAI.exe" 0
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "DisplayName" "${PRODUCT}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "DisplayVersion" "2.1.1"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "Publisher" "Manus AI"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "DisplayIcon" "$INSTDIR\DocReadyAI.exe"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "UninstallString" '$\"$INSTDIR\Desinstalar.exe$\"'
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$DESKTOP\${PRODUCT}.lnk"
  Delete "$SMPROGRAMS\${PRODUCT}\${PRODUCT}.lnk"
  Delete "$SMPROGRAMS\${PRODUCT}\Desinstalar.lnk"
  RMDir "$SMPROGRAMS\${PRODUCT}"
  Delete "$DESKTOP\PDF para Markdown OCR.lnk"
  Delete "$SMPROGRAMS\PDF para Markdown OCR\PDF para Markdown OCR.lnk"
  Delete "$SMPROGRAMS\PDF para Markdown OCR\Desinstalar.lnk"
  RMDir "$SMPROGRAMS\PDF para Markdown OCR"
  !include "uninstall-files.nsh"
  Delete "$INSTDIR\Desinstalar.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}"
  ; Preserve user documents, Markdown output and AppData OCR cache.
SectionEnd
