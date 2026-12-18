!macro customInstallMode
  ; Keep the install-dir wizard, but force a per-user install so runtime files
  ; stay under a user-writable location next to the packaged executable.
  StrCpy $isForceCurrentInstall 1
!macroend

!macro _dsaRetryQuotedOldUninstall ROOT_KEY SUFFIX
  ${if} $R0 == 0
    Return
  ${endif}

  ; electron-builder's default NSIS template passes _?=$installationDir
  ; without quotes. Default per-user installs live under "Daily Stock Analysis",
  ; so old uninstallers can receive a split _? path and return code 2.
  DetailPrint "Retrying old uninstaller with quoted _? installation directory."
  !insertmacro readReg $R6 "${ROOT_KEY}" "${UNINSTALL_REGISTRY_KEY}" UninstallString
  ${if} $R6 == ""
    !ifdef UNINSTALL_REGISTRY_KEY_2
      !insertmacro readReg $R6 "${ROOT_KEY}" "${UNINSTALL_REGISTRY_KEY_2}" UninstallString
    !endif
  ${endif}
  ${if} $R6 == ""
    Goto DsaQuotedUninstallFailed_${SUFFIX}
  ${endif}

  !insertmacro GetInQuotes $R7 "$R6"
  !insertmacro readReg $R8 "${ROOT_KEY}" "${INSTALL_REGISTRY_KEY}" InstallLocation
  ${if} $R8 == ""
  ${andIf} $R7 != ""
    Push $R7
    Call GetFileParent
    Pop $R8
  ${endif}
  ${if} $R8 == ""
  ${orIf} $R7 == ""
    Goto DsaQuotedUninstallFailed_${SUFFIX}
  ${endif}

  ${if} $installMode == "CurrentUser"
  ${orIf} "${ROOT_KEY}" == "HKEY_CURRENT_USER"
    StrCpy $R9 "/currentuser"
  ${else}
    StrCpy $R9 "/allusers"
  ${endif}
  ${if} ${isDeleteAppData}
    StrCpy $R9 "$R9 --delete-app-data"
  ${else}
    StrCpy $R9 "$R9 --updated"
  ${endif}

  StrCpy $R5 "$PLUGINSDIR\old-uninstaller-quoted.exe"
  !insertmacro copyFile "$R7" "$R5"
  ClearErrors
  ExecWait '"$R5" /S /KEEP_APP_DATA $R9 "_?=$R8"' $R0
  IfErrors 0 DsaQuotedUninstallResult_${SUFFIX}

  ClearErrors
  ExecWait '"$R7" /S /KEEP_APP_DATA $R9 "_?=$R8"' $R0
  IfErrors DsaQuotedUninstallFailed_${SUFFIX} DsaQuotedUninstallResult_${SUFFIX}

DsaQuotedUninstallResult_${SUFFIX}:
  ${if} $R0 == 0
    Return
  ${endif}

DsaQuotedUninstallFailed_${SUFFIX}:
  MessageBox MB_OK|MB_ICONEXCLAMATION "$(uninstallFailed): $R0"
  DetailPrint "Quoted old uninstaller retry failed with code: $R0."
  SetErrorLevel 2
  Quit
!macroend

!macro customUnInstallCheck
  !insertmacro _dsaRetryQuotedOldUninstall SHELL_CONTEXT Shell
!macroend

!macro customUnInstallCheckCurrentUser
  !insertmacro _dsaRetryQuotedOldUninstall HKEY_CURRENT_USER CurrentUser
!macroend

!macro customInit
; Issue #179: per-user is the only supported overwrite mode. The silent
; /allusers lane (assistedInstaller) and HKLM-only legacy installations
; cannot run the per-user backup hook before their overwrite; when such
; a lane would delete an old database, stop with a bounded silent
; failure instead of losing history.
  !ifndef BUILD_UNINSTALLER
    ; installUtil.nsh macros are not visible at this expansion point, so
    ; use the native ReadRegStr. multiUser.nsh sets $installMode to "all"
    ; for the all-users lane.
    ${if} $installMode == "all"
    ${andIf} ${FileExists} "$INSTDIR\data\stock_analysis.db"
      MessageBox MB_OK|MB_ICONEXCLAMATION "检测到旧安装的数据库，但全体用户覆盖安装无法安全备份，安装已中止以保护历史数据。请手动备份该安装目录中的 data 文件夹后，使用每用户模式重新安装。" /SD IDOK
      SetErrorLevel 4
      Quit
    ${endif}
    ReadRegStr $0 HKEY_LOCAL_MACHINE "${INSTALL_REGISTRY_KEY}" "InstallLocation"
    ${if} $0 != ""
    ${andIf} ${FileExists} "$0\data\stock_analysis.db"
      MessageBox MB_OK|MB_ICONEXCLAMATION "检测到旧安装的数据库，但当前安装模式无法安全备份该机器级安装，安装已中止以保护历史数据。请手动备份其 data 文件夹后重新安装。" /SD IDOK
      SetErrorLevel 4
      Quit
    ${endif}
  !endif
!macroend

!macro customHeader
; Issue #179: declare the variable used by the default CHECK_APP_RUNNING
; implementation; defining customCheckAppRunning removes the automatic
; include/declaration from allowOnlyOneInstallerInstance.nsh.
!include "getProcessInfo.nsh"
Var pid
; Backup-only variables must stay installer-pass-only: the uninstaller
; pass compiles this header too and makensis -WX treats unreferenced
; variables as warning 6001 errors.
!ifndef BUILD_UNINSTALLER
Var dsaOldInstallDir
Var dsaBackupDir
Var dsaArchiveName
Var dsaGuardExit
Var dsaManifestHandle
!endif

; Reject system-protected directories (Program Files, Windows, etc.)
; to prevent runtime write failures for .env, data/ and logs/.
; .onVerifyInstDir is called on each change in the directory field;
; Abort grays out "Next" so the user cannot proceed with a blocked path.
Function .onVerifyInstDir
  Push $R0
  Push $R1

  ; --- Block $PROGRAMFILES (C:\Program Files on x64 installer) ---
  StrLen $R0 $PROGRAMFILES
  StrCpy $R1 $INSTDIR $R0
  StrCmp $R1 $PROGRAMFILES _dsa_reject

  ; --- Block $PROGRAMFILES64 ---
  StrLen $R0 $PROGRAMFILES64
  StrCpy $R1 $INSTDIR $R0
  StrCmp $R1 $PROGRAMFILES64 _dsa_reject

  ; --- Block $PROGRAMFILES32 (C:\Program Files (x86)) ---
  StrLen $R0 $PROGRAMFILES32
  StrCpy $R1 $INSTDIR $R0
  StrCmp $R1 $PROGRAMFILES32 _dsa_reject

  ; --- Block $WINDIR (C:\Windows and subdirectories) ---
  StrLen $R0 $WINDIR
  StrCpy $R1 $INSTDIR $R0
  StrCmp $R1 $WINDIR _dsa_reject

  Pop $R1
  Pop $R0
  Return

_dsa_reject:
  Pop $R1
  Pop $R0
  Abort
FunctionEnd
!macroend

; Issue #179: back up the old runtime database before the NSIS section
; removes/replaces the previous installation. This hook runs at the
; CHECK_APP_RUNNING position, before the old uninstaller deletes the
; install directory, and only after the default wait-for-app-exit logic
; finished, plus a bounded wait for the previous bundled backend, so
; the files are at rest. The database is snapshotted with the packaged
; desktop_db_guard helper (the same src/services/desktop_db_guard
; implementation used at runtime): a single-file logical SQLite
; snapshot (Connection.backup, committed WAL included) published to a
; UNIQUE archive directory under the durable .dsa-desktop-db-archive
; root. Earlier archives and their manifests are retained verbatim;
; nothing is deleted to make the publish succeed. On success an
; active-intent.txt pointer names the validated archive; the new app
; follows that pointer on first launch (manifest source
; "nsis-preinstall" skips the same-version stale check, so manual
; same-version reinstalls also restore). The original physical group
; (main/WAL/SHM) is byte-archived into the archive's raw/ subfolder
; BEFORE the guard opens the source, and every existing group file must
; copy cleanly or the install aborts with exit code 3 (sidecar-only
; source: 99; raw copy failure: 97) before any old file is removed.
; .env/AlphaSift/logs are
; optional assets copied best-effort; the mandatory database must be
; snapshotted, published and the pointer written before the install may
; proceed, otherwise the installer aborts with exit code 3 (sidecar-only
; source: 99) before any old file is removed, keeping every existing
; archive intact.
!macro customCheckAppRunning
  !insertmacro _CHECK_APP_RUNNING

  !ifndef BUILD_UNINSTALLER
    !insertmacro _dsaBackupRuntimeBeforeUninstall
  !endif
!macroend

; Precise single-file raw-group copy: a file that exists on the source
; MUST land on the destination or installation aborts (exit 3) before the
; old uninstaller runs — a silently missing original main/WAL/SHM would
; otherwise be reported as a successful backup. CopyFiles sets the error
; flag on failure; the destination FileExists check catches silent
; zero-byte/skipped copies as well.
!macro _dsaPreciseCopyExisting SOURCE DEST
  ${if} ${FileExists} "${SOURCE}"
    CopyFiles /SILENT "${SOURCE}" "${DEST}"
    ${if} ${Errors}
      StrCpy $dsaGuardExit 97
    ${endif}
    ${unless} ${FileExists} "${DEST}"
      StrCpy $dsaGuardExit 97
    ${endunless}
  ${endif}
!macroend

!macro _dsaBackupRuntimeBeforeUninstall
  ; The wizard may point $INSTDIR at a different directory than the
  ; previous installation. Locate the old install the same way the
  ; locked template's own uninstaller does: registered InstallLocation
  ; first, then the parent of the registered quoted UninstallString,
  ; then $INSTDIR as the last resort.
  StrCpy $dsaOldInstallDir ""
  !insertmacro readReg $dsaOldInstallDir "HKEY_CURRENT_USER" "${INSTALL_REGISTRY_KEY}" "InstallLocation"
  ${if} $dsaOldInstallDir == ""
    !insertmacro readReg $0 "HKEY_CURRENT_USER" "${UNINSTALL_REGISTRY_KEY}" "UninstallString"
    ${if} $0 == ""
      !ifdef UNINSTALL_REGISTRY_KEY_2
        !insertmacro readReg $0 "HKEY_CURRENT_USER" "${UNINSTALL_REGISTRY_KEY_2}" "UninstallString"
      !endif
    ${endif}
    ${if} $0 != ""
      !insertmacro GetInQuotes $1 "$0"
      ${if} $1 != ""
        Push $1
        Call GetFileParent
        Pop $dsaOldInstallDir
      ${endif}
    ${endif}
  ${endif}
  ${if} $dsaOldInstallDir == ""
    StrCpy $dsaOldInstallDir "$INSTDIR"
  ${endif}

  ; Any SQLite group file means expected history: back it up before the
  ; old uninstaller removes the install directory. Sidecars without a
  ; main database cannot produce a logical snapshot, so that state also
  ; aborts instead of uninstalling the only evidence.
  ${if} ${FileExists} "$dsaOldInstallDir\data\stock_analysis.db"
  ${orIf} ${FileExists} "$dsaOldInstallDir\data\stock_analysis.db-wal"
  ${orIf} ${FileExists} "$dsaOldInstallDir\data\stock_analysis.db-shm"
    DetailPrint "Backing up existing database before replacing the old installation."
    ; Bounded wait for the previous installation's bundled backend (the
    ; default CHECK_APP_RUNNING only recognizes Electron). Never kills
    ; arbitrary same-name processes: if it will not exit, fail bounded.
    StrCpy $1 0
    ${Do}
      !insertmacro FIND_PROCESS "stock_analysis.exe" $R0
      ${if} $R0 != 0
        ${ExitDo}
      ${endIf}
      IntOp $1 $1 + 1
      ${if} $1 > 15
        MessageBox MB_OK|MB_ICONEXCLAMATION "检测到旧版后台分析进程仍在运行且未退出（可能正在写入数据库），安装已中止以保护历史数据。请确认其退出后重新运行安装程序。" /SD IDOK
        SetErrorLevel 5
        Quit
      ${endIf}
      Sleep 1000
    ${Loop}
    File /oname=$PLUGINSDIR\desktop_db_guard.exe "${BUILD_RESOURCES_DIR}\desktop_db_guard.exe"
    ; The durable archive root lives outside the disposable update-backup
    ; directory. Each install publishes its own uniquely named archive;
    ; earlier archives stay retained and are never deleted or silently
    ; replaced (the last good snapshot is never removed to make a rename
    ; pass).
    StrCpy $dsaBackupDir "$APPDATA\${APP_PACKAGE_NAME}\.dsa-desktop-db-archive"
    ; $HWNDPARENT is zero under silent /S installs (NSIS Ui.c creates no
    ; main dialog), so derive the unique name from GetTickCount with an
    ; existence-check loop instead.
    StrCpy $1 0
    ${Do}
      System::Call 'kernel32::GetTickCount() i.r0'
      IntOp $0 $0 + $1
      StrCpy $dsaArchiveName "nsis-preinstall-$0"
      ${if} ${FileExists} "$dsaBackupDir\$dsaArchiveName"
        IntOp $1 $1 + 1
      ${else}
        ${ExitDo}
      ${endIf}
    ${Loop}
    RMDir /r "$dsaBackupDir\staging\$dsaArchiveName"
    CreateDirectory "$dsaBackupDir\staging\$dsaArchiveName\data"

    ; Original physical group (main/WAL/SHM) is byte-archived BEFORE the
    ; guard opens the source: even a read-only SQLite open rebuilds the
    ; -shm sidecar, so copying after the snapshot would archive rewritten
    ; SHM bytes. The app is at rest here (backend exit confirmed above),
    ; so a plain copy is the complete evidence set. Any existing group
    ; file that fails to copy aborts the install (exit 3) before the old
    ; uninstaller removes anything.
    CreateDirectory "$dsaBackupDir\staging\$dsaArchiveName\raw"
    !insertmacro _dsaPreciseCopyExisting "$dsaOldInstallDir\data\stock_analysis.db" "$dsaBackupDir\staging\$dsaArchiveName\raw\stock_analysis.db"
    !insertmacro _dsaPreciseCopyExisting "$dsaOldInstallDir\data\stock_analysis.db-wal" "$dsaBackupDir\staging\$dsaArchiveName\raw\stock_analysis.db-wal"
    !insertmacro _dsaPreciseCopyExisting "$dsaOldInstallDir\data\stock_analysis.db-shm" "$dsaBackupDir\staging\$dsaArchiveName\raw\stock_analysis.db-shm"

    ${if} $dsaGuardExit != 97
      ${if} ${FileExists} "$dsaOldInstallDir\data\stock_analysis.db"
        nsExec::Exec `"$PLUGINSDIR\desktop_db_guard.exe" --desktop-db-snapshot "$dsaOldInstallDir\data\stock_analysis.db" --desktop-db-snapshot-output "$dsaBackupDir\staging\$dsaArchiveName\data\stock_analysis.db" --desktop-db-identity-report "$PLUGINSDIR\dsa-guard-report.json"`
        Pop $dsaGuardExit
      ${else}
        StrCpy $dsaGuardExit 99
      ${endif}
    ${endif}

    ${if} $dsaGuardExit == 0
      ${if} ${FileExists} "$dsaOldInstallDir\.env"
        CopyFiles /SILENT "$dsaOldInstallDir\.env" "$dsaBackupDir\staging\$dsaArchiveName\.env"
      ${endif}
      ${if} ${FileExists} "$dsaOldInstallDir\logs\desktop.log"
        CreateDirectory "$dsaBackupDir\staging\$dsaArchiveName\logs"
        CopyFiles /SILENT "$dsaOldInstallDir\logs\desktop.log" "$dsaBackupDir\staging\$dsaArchiveName\logs\desktop.log"
      ${endif}
      ${if} ${FileExists} "$dsaOldInstallDir\data\alphasift\hotspots.json"
        CopyFiles /SILENT "$dsaOldInstallDir\data\alphasift\hotspots.json" "$dsaBackupDir\staging\$dsaArchiveName\data\alphasift\hotspots.json"
      ${endif}
      ${if} ${FileExists} "$dsaOldInstallDir\data\alphasift\hotspot.history.jsonl"
        CopyFiles /SILENT "$dsaOldInstallDir\data\alphasift\hotspot.history.jsonl" "$dsaBackupDir\staging\$dsaArchiveName\data\alphasift\hotspot.history.jsonl"
      ${endif}
      ${if} ${FileExists} "$dsaOldInstallDir\data\alphasift\snapshot.last_good.json"
        CopyFiles /SILENT "$dsaOldInstallDir\data\alphasift\snapshot.last_good.json" "$dsaBackupDir\staging\$dsaArchiveName\data\alphasift\snapshot.last_good.json"
      ${endif}

      ; The manifest is the commit marker; checked NSIS error flags gate
      ; the publish step.
      ClearErrors
      FileOpen $dsaManifestHandle "$dsaBackupDir\staging\$dsaArchiveName\runtime-state.json" w
      ${if} ${Errors}
        StrCpy $dsaGuardExit 98
      ${else}
        FileWrite $dsaManifestHandle "{$\"appVersion$\": $\"${VERSION}$\", $\"source$\": $\"nsis-preinstall$\", $\"files$\": [$\".env$\", $\"data/stock_analysis.db$\"]}"
        FileClose $dsaManifestHandle
        ${if} ${Errors}
          StrCpy $dsaGuardExit 98
        ${endif}
      ${endif}
    ${endif}

    ${if} $dsaGuardExit == 0
      ; Publish to the unique archive name (no conflicts, nothing
      ; deleted), then point the active intent at this archive.
      ClearErrors
      Rename "$dsaBackupDir\staging\$dsaArchiveName" "$dsaBackupDir\$dsaArchiveName"
      ${if} ${Errors}
        ClearErrors
        StrCpy $dsaGuardExit 98
      ${endif}
      ${if} $dsaGuardExit == 0
        ClearErrors
        Delete "$dsaBackupDir\active-intent.txt.new"
        FileOpen $dsaManifestHandle "$dsaBackupDir\active-intent.txt.new" w
        ${if} ${Errors}
          StrCpy $dsaGuardExit 98
        ${else}
          FileWrite $dsaManifestHandle "$dsaArchiveName"
          FileClose $dsaManifestHandle
          ${if} ${Errors}
            StrCpy $dsaGuardExit 98
          ${else}
            Delete "$dsaBackupDir\active-intent.txt"
            Rename "$dsaBackupDir\active-intent.txt.new" "$dsaBackupDir\active-intent.txt"
            ${if} ${Errors}
              ClearErrors
              StrCpy $dsaGuardExit 98
            ${endif}
          ${endif}
        ${endif}
      ${endif}
      ${if} $dsaGuardExit != 0
        ClearErrors
        RMDir /r "$dsaBackupDir\staging\$dsaArchiveName"
        MessageBox MB_OK|MB_ICONEXCLAMATION "无法发布数据库备份，安装已中止以保护历史数据。既有备份保持原样，请先手动备份安装目录中的 data 文件夹，再重新运行安装程序。" /SD IDOK
        SetErrorLevel 3
        Quit
      ${endif}
    ${else}
      RMDir /r "$dsaBackupDir\staging\$dsaArchiveName"
      MessageBox MB_OK|MB_ICONEXCLAMATION "无法备份现有数据库（错误码 $dsaGuardExit），安装已中止以保护历史数据。既有备份保持原样，请先手动备份安装目录中的 data 文件夹，再重新运行安装程序。" /SD IDOK
      SetErrorLevel 3
      Quit
    ${endif}
  ${endif}
!macroend
