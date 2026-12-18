# Issue #179 Windows 桌面验收 harness（真实 NSIS/便携/应用内更新）。
#
# 隔离边界（必须在一次性 GitHub runner 或显式授权的隔离环境运行）：
#   - Electron/NSIS 解析真实 roaming AppData（SHGetFolderPath），不受
#     进程环境变量影响；harness 只能运行在专用 ephemeral runner 上
#     （profile gate 强制检测既有真实安装并拒绝），全部桌面进程由
#     本脚本启动并跟踪；进程停止只针对本脚本启动的 Process 对象
#     （finally 兜底）与记录安装路径下的捆绑 backend，绝不按进程名
#     全量清理，真实本机用户数据库与同名进程不受影响。
#   - 旧基线安装器由调用方提供：打包前已整体替换空白 .env.example
#     （不读取/不比较/不输出旧值），版本低于候选；旧测试安装只在
#     隔离目录，不上传、不签名、不发布。
#   - 断言以「可区分的 SQLite main/WAL 记录身份」为准（真实 fixture
#     经 scripts/make-desktop-sqlite-fixture.py 生成，schema 与生产
#     ORM 一致），不以安装成功或文件完整性冒充恢复成功。
param(
  [Parameter(Mandatory = $true)][string]$OldInstaller,
  [Parameter(Mandatory = $true)][string]$CandidateInstaller,
  [Parameter(Mandatory = $true)][string]$CandidateWinUnpacked,
  [Parameter(Mandatory = $true)][string]$CandidateDist,
  [Parameter(Mandatory = $true)][string]$RepoRoot,
  [Parameter(Mandatory = $true)][string]$EvidenceDir,
  [string]$PythonBin = 'python',
  [string]$NodeBin = 'node',
  [string]$FeedPort = '18081',
  [string]$CdpPort = '9222',
  [switch]$GatedRunner
)

$ErrorActionPreference = 'Stop'
$candidateExeName = 'Daily Stock Analysis.exe'
$script:DesktopProcesses = New-Object System.Collections.Generic.List[object]
$script:FeedProcesses = New-Object System.Collections.Generic.List[object]
$script:Results = [ordered]@{}

function Write-Step {
  param([string]$Name)
  Write-Host ""
  Write-Host "=== accept-desktop: $Name ==="
}

function Start-DesktopApp {
  # Electron/NSIS 用 SHGetFolderPath(CSIDL_APPDATA) 解析 roaming
  # AppData，不读进程 APPDATA 环境变量——真实 profile 就是已知的
  # runner 用户 AppData。本 harness 只能在专用 ephemeral runner 上
  # 运行（profile gate 下方强制），进程对象全部被跟踪，停止时只
  # 结束本脚本启动的进程与其同路径 backend。
  param(
    [string]$ExePath,
    [string]$LogDir,
    [switch]$NoPortWait,
    [string]$CdpPortValue = ''
  )
  if (Test-Path $LogDir) {
    Remove-Item (Join-Path $LogDir '*.log') -Force -ErrorAction SilentlyContinue
  }
  $argList = @()
  if ($CdpPortValue -ne '') {
    $argList += "--remote-debugging-port=$CdpPortValue"
  }
  $process = if ($argList.Count -gt 0) {
    Start-Process -FilePath $ExePath -ArgumentList $argList -PassThru
  } else {
    Start-Process -FilePath $ExePath -PassThru
  }
  # 记录启动时的 exe 完整路径：Electron 父进程退出后 Process.Path
  # 不可再依赖，清理孤儿 backend 需要这个路径仍可比较。
  $script:DesktopProcesses.Add(@{ Process = $process; ExePath = (Resolve-Path $ExePath).Path }) | Out-Null
  if ($NoPortWait) {
    return @{ Process = $process; Port = 0; ExePath = (Resolve-Path $ExePath).Path }
  }
  $deadline = (Get-Date).AddSeconds(75)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 800
    $logPath = Join-Path $LogDir 'desktop.log'
    if (Test-Path $logPath) {
      $match = Select-String -Path $logPath -Pattern 'Using port (\d+)' | Select-Object -Last 1
      if ($match) {
        return @{ Process = $process; Port = [int]$match.Matches[0].Groups[1].Value; ExePath = (Resolve-Path $ExePath).Path }
      }
    }
  }
  throw "desktop app did not report a backend port within 75s ($ExePath)"
}

function Stop-TrackedProcesses {
  # 只结束跟踪的桌面进程与其同一路径下的捆绑 backend（孤儿化
  # 防护）；绝不按进程名全量清理，真实同名进程不受影响。Electron
  # 父进程已退出时仍按记录的 exe 路径清理孤儿 backend（存在孤儿化
  # backend 的合成场景）；backend 路径用目录边界锚定的完整路径比较，
  # 无锚前缀会把 install-a 误匹配到 install-a-b。
  foreach ($tracked in $script:DesktopProcesses) {
    $exePath = $tracked.ExePath
    $process = $tracked.Process
    if (-not $exePath -and $process -and -not $process.HasExited) {
      $exePath = $process.Path
    }
    if ($exePath) {
      $exeDirWithSep = (Split-Path $exePath -Parent).TrimEnd('\') + '\'
      Get-Process -Name 'stock_analysis' -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($exeDirWithSep, [StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    }
    if ($process -and -not $process.HasExited) {
      Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
  }
  foreach ($process in $script:FeedProcesses) {
    if (-not $process.HasExited) {
      Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
    }
  }
  $script:DesktopProcesses.Clear()
  $script:FeedProcesses.Clear()
  Start-Sleep -Seconds 2
}

function New-SqliteFixture {
  # 子进程输出管道到 Out-Host（避免混入函数返回流），保留退出码。
  param([string]$Directory, [string]$Stem)
  $generator = Join-Path $RepoRoot 'scripts\make-desktop-sqlite-fixture.py'
  $output = & $PythonBin $generator --dir $Directory --stem $Stem 2>&1 | Out-Host
  if ($LASTEXITCODE -ne 0) { throw "fixture generation failed for $Stem" }
  $frozen = Join-Path $Directory 'frozen'
  return @{
    Database = Join-Path $frozen 'stock_analysis.db'
    Wal      = Join-Path $frozen 'stock_analysis.db-wal'
    Ids      = @("$Stem-main", "$Stem-wal")
    DataDir  = $frozen
  }
}

function Get-FileSha256 {
  param([string]$Path)
  if (-not (Test-Path $Path)) { return '<absent>' }
  return (Get-FileHash $Path -Algorithm SHA256).Hash
}

function Copy-FixtureInto {
  param([hashtable]$Fixture, [string]$DataDir)
  New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
  Copy-Item $Fixture.Database (Join-Path $DataDir 'stock_analysis.db') -Force
  Copy-Item $Fixture.Wal (Join-Path $DataDir 'stock_analysis.db-wal') -Force
}

function Install-Silent {
  param([string]$Installer, [string]$Directory)
  New-Item -ItemType Directory -Force -Path $Directory | Out-Null
  $process = Start-Process -FilePath $Installer -ArgumentList "/S", "/D=$Directory" -Wait -PassThru
  return $process.ExitCode
}

function Invoke-ApiJson {
  param([int]$Port, [string]$Path)
  $response = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port$Path" -TimeoutSec 5
  if ($response.StatusCode -ne 200) { throw "API $Path returned $($response.StatusCode)" }
  return ($response.Content | ConvertFrom-Json)
}

function Get-HistoryIds {
  param([int]$Port)
  $history = Invoke-ApiJson -Port $Port -Path '/api/v1/history?stock_code=600519&limit=30'
  return @($history.items | ForEach-Object { $_.query_id } | Sort-Object)
}

function Assert-IdsEqual {
  param([object]$Actual, [string[]]$Expected, [string]$Label)
  $actualIds = @($Actual | Sort-Object)
  $expectedIds = @($Expected | Sort-Object)
  if ($actualIds.Count -ne $expectedIds.Count) {
    throw "$Label identity mismatch: expected [$($expectedIds -join ', ')] got [$($actualIds -join ', ')]"
  }
  for ($i = 0; $i -lt $expectedIds.Count; $i++) {
    if ($actualIds[$i] -ne $expectedIds[$i]) {
      throw "$Label identity mismatch: expected [$($expectedIds -join ', ')] got [$($actualIds -join ', ')]"
    }
  }
  Write-Host "$Label OK: ids [$($actualIds -join ', ')]"
}

function Wait-BackendReady {
  param([hashtable]$App, [int]$TimeoutSec = 75)
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    try {
      $health = Invoke-ApiJson -Port $App.Port -Path '/api/health'
      if ($health) { return $health }
    } catch {
      Start-Sleep -Milliseconds 800
    }
  }
  throw "backend health not reachable within ${TimeoutSec}s on port $($App.Port)"
}

function Assert-BackendAbsent {
  param([string]$LogDir, [string]$Label)
  $logPath = Join-Path $LogDir 'desktop.log'
  $deadline = (Get-Date).AddSeconds(20)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 2
    if (Test-Path $logPath) {
      $log = Get-Content $logPath -Raw
      if ($log -match 'Startup blocked before backend launch') {
        if ($log -match '\[backend\] spawned') {
          throw "$Label blocked startup still spawned a backend"
        }
        Write-Host "$Label OK: startup blocked, backend not launched"
        return
      }
    }
  }
  throw "$Label expected a blocked startup but none was recorded in $logPath"
}

function New-CorruptDatabase {
  param([string]$DataDir)
  New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
  [IO.File]::WriteAllBytes((Join-Path $DataDir 'stock_analysis.db'), [Text.Encoding]::ASCII.GetBytes('half-restored garbage bytes'))
}

try {
  # ============================================================
  Write-Step 'profile gate: dedicated ephemeral runner only'
  # Electron/NSIS 解析真实 roaming AppData（SHGetFolderPath），不受
  # 进程环境变量影响：harness 必须运行在专用 ephemeral runner 上
  # （GatedRunner 显式声明），并在真实 profile 中检测到既有 DSA 安装
  # 时拒绝运行，确保清理只发生在受控 fixture 上。
  if (-not $GatedRunner) {
    throw 'harness must run on a dedicated ephemeral runner; pass -GatedRunner only from the gated CI acceptance step'
  }
  $knownAppData = [Environment]::GetFolderPath('ApplicationData')
  if (-not $knownAppData -or $knownAppData -notlike "$env:USERPROFILE\AppData\Roaming") {
    throw "unexpected roaming AppData known folder: $knownAppData"
  }
  $dsaProfileRoot = Join-Path $knownAppData 'daily-stock-analysis-desktop'
  $uninstallKeys = @(
    'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*'
  )
  $preexistingInstall = Get-ItemProperty $uninstallKeys -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -like '*Daily Stock Analysis*' }
  if ($preexistingInstall) {
    throw 'a real Daily Stock Analysis installation exists on this machine; harness requires a dedicated ephemeral runner'
  }
  if (Test-Path $dsaProfileRoot) {
    # 之前 fixture 的残留：tracked 子进程已停时才允许清掉重跑。
    Write-Host "removing stale harness profile: $dsaProfileRoot"
    Remove-Item -Recurse -Force $dsaProfileRoot
  }
  $workRoot = Join-Path $env:RUNNER_TEMP ("dsa-accept-" + [guid]::NewGuid().ToString('N'))
  New-Item -ItemType Directory -Force -Path $workRoot | Out-Null
  New-Item -ItemType Directory -Force -Path $EvidenceDir | Out-Null
  Write-Host "work root: $workRoot"
  Write-Host "profile root (real known folder): $dsaProfileRoot"

  $fixtureOld = New-SqliteFixture -Directory (Join-Path $workRoot 'fx-old') -Stem 'oldacc'
  $fixtureTarget = New-SqliteFixture -Directory (Join-Path $workRoot 'fx-target') -Stem 'tgacc'
  $fixtureB = New-SqliteFixture -Directory (Join-Path $workRoot 'fx-b') -Stem 'bacc'
  $fixtureUpdate = New-SqliteFixture -Directory (Join-Path $workRoot 'fx-update') -Stem 'updacc'
  $candidateExeName = 'Daily Stock Analysis.exe'

  # ============================================================
  Write-Step 'scenario 1: real NSIS manual same-directory overwrite keeps both records'
  $dirA = Join-Path $workRoot 'install-a'
  if ((Install-Silent -Installer $OldInstaller -Directory $dirA) -ne 0) { throw 'old installer failed (scenario 1)' }
  if (-not (Test-Path (Join-Path $dirA $candidateExeName))) { throw 'old install missing exe' }
  Copy-FixtureInto -Fixture $fixtureOld -DataDir (Join-Path $dirA 'data')
  Stop-TrackedProcesses
  $exit1 = Install-Silent -Installer $CandidateInstaller -Directory $dirA
  if ($exit1 -ne 0) { throw "candidate same-directory overwrite failed: $exit1" }
  $app1 = Start-DesktopApp -ExePath (Join-Path $dirA $candidateExeName) -LogDir (Join-Path $dirA 'logs')
  Wait-BackendReady -App $app1 | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $app1.Port) -Expected $fixtureOld.Ids -Label 'scenario 1 same-dir ids'
  Stop-TrackedProcesses
  $restart1 = Start-DesktopApp -ExePath (Join-Path $dirA $candidateExeName) -LogDir (Join-Path $dirA 'logs')
  Wait-BackendReady -App $restart1 | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $restart1.Port) -Expected $fixtureOld.Ids -Label 'scenario 1 restart ids'
  Stop-TrackedProcesses
  $script:Results['scenario1'] = 'pass'

  # ============================================================
  Write-Step 'scenario 2: A->B overwrite restores A history into B; B valid target wins; archive durable'
  $dirB = Join-Path $workRoot 'install-b'
  # (a) 真实升级：A 有历史、B 全新 → 候选安装后 A 数据经 NSIS 快照
  #     恢复到 B（B 无有效目标时按 active intent 恢复）。
  if ((Install-Silent -Installer $OldInstaller -Directory $dirA) -ne 0) { throw 'old installer failed (scenario 2a)' }
  Copy-FixtureInto -Fixture $fixtureOld -DataDir (Join-Path $dirA 'data')
  $exit2 = Install-Silent -Installer $CandidateInstaller -Directory $dirB
  if ($exit2 -ne 0) { throw "candidate different-directory install failed: $exit2" }
  $app2 = Start-DesktopApp -ExePath (Join-Path $dirB $candidateExeName) -LogDir (Join-Path $dirB 'logs')
  Wait-BackendReady -App $app2 | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $app2.Port) -Expected $fixtureOld.Ids -Label 'scenario 2a A->B restored ids'
  Stop-TrackedProcesses
  $archiveRoot = Join-Path $knownAppData 'daily-stock-analysis-desktop\.dsa-desktop-db-archive'
  if (-not (Test-Path $archiveRoot)) { throw 'scenario 2a durable archive root missing' }
  $intent2aPath = Join-Path $archiveRoot 'active-intent.txt'
  if (-not (Test-Path $intent2aPath)) { throw 'scenario 2a active intent missing' }
  $intent2aArchive = (Get-Content $intent2aPath -Raw).Trim()
  if (-not $intent2aArchive) { throw 'scenario 2a active intent is empty' }
  Write-Host 'scenario 2a OK: A history restored into B; durable archive exists outside A tree'
  # (b) 真实注册 A2 → 已有独立数据的 B2：先装老 A2（注册 A2）并植入
  #     fixture；B2 不预安装——直接在其安装路径新建 data 种入独立
  #     fixture 并记录实际散列。candidate 安装到 B2 时 hook 快照注册
  #     的 A2（受控原始字节，任何可写启动之前记录），落位后、任何
  #     B2 可写启动之前先比对目标散列（可写后端启动会正常改变冻库/
  #     WAL 字节），随后按业务身份双次真后端校验。
  $dirA2 = Join-Path $workRoot 'install-a2'
  if ((Install-Silent -Installer $OldInstaller -Directory $dirA2) -ne 0) { throw 'old installer failed (scenario 2b A2)' }
  Copy-FixtureInto -Fixture $fixtureOld -DataDir (Join-Path $dirA2 'data')
  # A2 受控源字节：此刻 A2 尚未被任何可写启动触碰。
  $a2SourceHashes = @{
    main = Get-FileSha256 (Join-Path $dirA2 'data\stock_analysis.db')
    wal  = Get-FileSha256 (Join-Path $dirA2 'data\stock_analysis.db-wal')
  }
  $dirB2 = Join-Path $workRoot 'install-b2'
  Copy-FixtureInto -Fixture $fixtureB -DataDir (Join-Path $dirB2 'data')
  $b2SeedHashes = @{
    (Join-Path $dirB2 'data\stock_analysis.db')     = Get-FileSha256 (Join-Path $dirB2 'data\stock_analysis.db')
    (Join-Path $dirB2 'data\stock_analysis.db-wal') = Get-FileSha256 (Join-Path $dirB2 'data\stock_analysis.db-wal')
  }
  # candidate 安装到 B2：hook 快照注册 A2 → uninstall A2 → 落位 B2。
  $exit2b = Install-Silent -Installer $CandidateInstaller -Directory $dirB2
  if ($exit2b -ne 0) { throw 'scenario 2b A2->B2 candidate install failed' }
  # 任何 B2 可写启动之前：目标字节必须与种入值一致。
  foreach ($b2File in $b2SeedHashes.Keys) {
    if ((Get-FileSha256 $b2File) -ne $b2SeedHashes[$b2File]) {
      throw "scenario 2b B2 target bytes changed before first launch: $b2File"
    }
  }
  $app2b = Start-DesktopApp -ExePath (Join-Path $dirB2 $candidateExeName) -LogDir (Join-Path $dirB2 'logs')
  Wait-BackendReady -App $app2b | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $app2b.Port) -Expected $fixtureB.Ids -Label 'scenario 2b B2 keeps ids'
  Stop-TrackedProcesses
  $restart2b = Start-DesktopApp -ExePath (Join-Path $dirB2 $candidateExeName) -LogDir (Join-Path $dirB2 'logs')
  Wait-BackendReady -App $restart2b | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $restart2b.Port) -Expected $fixtureB.Ids -Label 'scenario 2b restart keeps ids'
  Stop-TrackedProcesses
  # active intent 指向本次 A2 快照发布的 archive，raw/main 与 raw/WAL
  # 必须与 A2 受控源字节一致（raw 先于 guard 打开做字节保留）。本
  # 场景 fixture 冻结组只有主库与 WAL 两件（无 SHM），raw 断言相应
  # 只覆盖两件；三件组语义（含 guard 打开不重建 SHM）由真实 SQLite
  # Node 回放覆盖。
  $intent2bPath = Join-Path $archiveRoot 'active-intent.txt'
  if (-not (Test-Path $intent2bPath)) { throw 'scenario 2b active intent missing after A2->B2 install' }
  $intent2bArchive = (Get-Content $intent2bPath -Raw).Trim()
  if (-not $intent2bArchive) { throw 'scenario 2b active intent is empty' }
  if ($intent2bArchive -eq $intent2aArchive) { throw 'scenario 2b active intent was not superseded by the A2 snapshot' }
  $rawSource2b = Join-Path $archiveRoot "$intent2bArchive\raw"
  if ((Get-FileSha256 (Join-Path $rawSource2b 'stock_analysis.db')) -ne $a2SourceHashes.main) {
    throw 'scenario 2b raw main bytes differ from the controlled A2 source'
  }
  if ((Get-FileSha256 (Join-Path $rawSource2b 'stock_analysis.db-wal')) -ne $a2SourceHashes.wal) {
    throw 'scenario 2b raw WAL bytes differ from the controlled A2 source'
  }
  # 更早 candidate 安装发布的独立 archive 跨场景保留。
  if (-not (Test-Path (Join-Path $archiveRoot $intent2aArchive))) {
    throw 'scenario 2b earlier candidate archive (2a) was removed'
  }
  Write-Host "scenario 2b OK: A2 raw source archived under $intent2bArchive with controlled bytes; B2 target exact before launch; earlier archive $intent2aArchive retained"
  $script:Results['scenario2'] = 'pass (2b registered A2->existing B2; A2 raw verified; B2 exact pre-launch; earlier archive retained)'

  # ============================================================
  Write-Step 'scenario 3: corrupt database aborts overwrite (byte/hash compared before overwrite)'
  $dirC = Join-Path $workRoot 'install-c'
  if ((Install-Silent -Installer $OldInstaller -Directory $dirC) -ne 0) { throw 'old installer failed (scenario 3)' }
  $oldExe = Join-Path $dirC $candidateExeName
  $oldExeHashBefore = Get-FileSha256 $oldExe
  New-CorruptDatabase -DataDir (Join-Path $dirC 'data')
  $corruptHashBefore = Get-FileSha256 (Join-Path $dirC 'data\stock_analysis.db')
  $exit3 = Install-Silent -Installer $CandidateInstaller -Directory $dirC
  if ($exit3 -eq 0) { throw 'scenario 3 installer succeeded on a corrupt database; backup gate did not abort' }
  if ($exit3 -ne 3) { throw "scenario 3 expected backup-gate exit code 3, got $exit3" }
  if ((Get-FileSha256 $oldExe) -ne $oldExeHashBefore) { throw 'scenario 3 old exe bytes changed by aborted install' }
  if ((Get-FileSha256 (Join-Path $dirC 'data\stock_analysis.db')) -ne $corruptHashBefore) { throw 'scenario 3 corrupt source bytes changed' }
  Write-Host 'scenario 3 OK'
  $script:Results['scenario3'] = 'pass'

  # ============================================================
  Write-Step 'scenario 4: sidecar-only data aborts overwrite and keeps the evidence'
  $dirD = Join-Path $workRoot 'install-d'
  if ((Install-Silent -Installer $OldInstaller -Directory $dirD) -ne 0) { throw 'old installer failed (scenario 4)' }
  $dataDirD = Join-Path $dirD 'data'
  New-Item -ItemType Directory -Force -Path $dataDirD | Out-Null
  Copy-Item $fixtureOld.Wal (Join-Path $dataDirD 'stock_analysis.db-wal') -Force
  $sidecarHashBefore = Get-FileSha256 (Join-Path $dataDirD 'stock_analysis.db-wal')
  $exit4 = Install-Silent -Installer $CandidateInstaller -Directory $dirD
  if ($exit4 -eq 0) { throw 'scenario 4 installer succeeded with sidecar-only data' }
  if ($exit4 -ne 3) { throw "scenario 4 expected backup-gate exit code 3, got $exit4" }
  if ((Get-FileSha256 (Join-Path $dataDirD 'stock_analysis.db-wal')) -ne $sidecarHashBefore) { throw 'scenario 4 sidecar bytes changed' }
  Write-Host 'scenario 4 OK'
  # scenario 4 的 abort 有意保留仅含 WAL 的受控 D。后续 scenario 6
  # 的候选安装会让 NSIS hook 快照这个仍处于注册状态的安装：仅含
  # WAL 的组会以 exit 99 中止安装、scenario 6 断言不可达。证据捕获
  # 完成后立即把 D 修复为有效的库对（快照可安全通过）。
  Copy-FixtureInto -Fixture $fixtureTarget -DataDir $dataDirD
  $script:Results['scenario4'] = 'pass (controlled D repaired to a valid pair after evidence capture)'

  # ============================================================
  Write-Step 'scenario 5: portable win-unpacked copy keeps existing history and boots fresh'
  $portableDir = Join-Path $workRoot 'portable'
  Copy-Item $CandidateWinUnpacked $portableDir -Recurse -Force
  if (Test-Path (Join-Path $portableDir 'Uninstall Daily Stock Analysis.exe')) {
    throw 'scenario 5 portable copy still carries an NSIS uninstaller'
  }
  Copy-FixtureInto -Fixture $fixtureTarget -DataDir (Join-Path $portableDir 'data')
  $app5 = Start-DesktopApp -ExePath (Join-Path $portableDir $candidateExeName) -LogDir (Join-Path $portableDir 'logs')
  Wait-BackendReady -App $app5 | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $app5.Port) -Expected $fixtureTarget.Ids -Label 'scenario 5 portable ids'
  Stop-TrackedProcesses
  $portableFresh = Join-Path $workRoot 'portable-fresh'
  Copy-Item $CandidateWinUnpacked $portableFresh -Recurse -Force
  $app5f = Start-DesktopApp -ExePath (Join-Path $portableFresh $candidateExeName) -LogDir (Join-Path $portableFresh 'logs')
  Wait-BackendReady -App $app5f | Out-Null
  $ids5f = Get-HistoryIds -Port $app5f.Port
  if ($ids5f.Count -ne 0) { throw "scenario 5 fresh portable should have empty history, got [$($ids5f -join ', ')]" }
  Write-Host 'scenario 5 OK'
  Stop-TrackedProcesses
  $script:Results['scenario5'] = 'pass'

  # ============================================================
  Write-Step 'scenario 6: missing/corrupt archive blocks writable startup, then repair recovers'
  # 全新候选目标（不复用 A：A→B 升级会移除唯一注册的旧安装）。
  $dirT = Join-Path $workRoot 'install-target'
  if ((Install-Silent -Installer $CandidateInstaller -Directory $dirT) -ne 0) { throw 'candidate install failed (scenario 6)' }
  # archive intent singular/current：本场景断言手工 in-app archive 的
  # 缺失/损坏声明会阻断可写启动。安装 dirT 时 hook 已为修复后的 D
  # 发布了未消费的唯一命名 NSIS 归档并写指针——仅删除指针不够：
  # 无指针唯一命名 finder 仍会选中 D 的归档、遮蔽本场景 fixture。
  # 因此在设置 in-app fixture 清单后显式发布 in-app-update 指针，
  # 让本场景只声明它实际测试的 DB（D 归档原样保留）。
  Remove-Item (Join-Path $dsaProfileRoot '.dsa-desktop-db-archive\active-intent.txt') -Force -ErrorAction SilentlyContinue
  $archiveData = Join-Path $dsaProfileRoot '.dsa-desktop-db-archive\in-app-update\data'
  New-Item -ItemType Directory -Force -Path $archiveData | Out-Null
  [IO.File]::WriteAllText(
    (Join-Path $dsaProfileRoot '.dsa-desktop-db-archive\in-app-update\runtime-state.json'),
    '{"appVersion":"3.20.0","source":"in-app-update","files":[".env","data/stock_analysis.db"]}'
  )
  [IO.File]::WriteAllText(
    (Join-Path $dsaProfileRoot '.dsa-desktop-db-archive\active-intent.txt'),
    'in-app-update'
  )
  $app6 = Start-DesktopApp -ExePath (Join-Path $dirT $candidateExeName) -LogDir (Join-Path $dirT 'logs') -NoPortWait
  Assert-BackendAbsent -LogDir (Join-Path $dirT 'logs') -Label 'scenario 6a missing declared db'
  Stop-TrackedProcesses
  if (-not (Test-Path (Join-Path $dsaProfileRoot '.dsa-desktop-db-archive\in-app-update\runtime-state.json'))) {
    throw 'scenario 6a archive manifest removed'
  }
  New-CorruptDatabase -DataDir $archiveData
  $app6b = Start-DesktopApp -ExePath (Join-Path $dirT $candidateExeName) -LogDir (Join-Path $dirT 'logs') -NoPortWait
  Assert-BackendAbsent -LogDir (Join-Path $dirT 'logs') -Label 'scenario 6b corrupt archive db'
  Stop-TrackedProcesses
  # (c) 修复：放入有效 fixture（先隔离占位文件）后重启恢复，修复后
  #     重启必须再次给出精确行集。
  $archivedCorrupt = Join-Path $archiveData 'stock_analysis.db'
  Move-Item $archivedCorrupt (Join-Path $archiveData 'stock_analysis.db.corrupt-retained') -Force
  Copy-FixtureInto -Fixture $fixtureOld -DataDir $archiveData
  $app6c = Start-DesktopApp -ExePath (Join-Path $dirT $candidateExeName) -LogDir (Join-Path $dirT 'logs')
  Wait-BackendReady -App $app6c | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $app6c.Port) -Expected $fixtureOld.Ids -Label 'scenario 6c repaired ids'
  Stop-TrackedProcesses
  $restart6c = Start-DesktopApp -ExePath (Join-Path $dirT $candidateExeName) -LogDir (Join-Path $dirT 'logs')
  Wait-BackendReady -App $restart6c | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $restart6c.Port) -Expected $fixtureOld.Ids -Label 'scenario 6c repaired restart ids'
  Stop-TrackedProcesses
  Write-Host 'scenario 6 OK'
  $script:Results['scenario6'] = 'pass (intent singular/current; repaired restart re-asserted)'

  # ============================================================
  Write-Step 'scenario 7: in-app update over loopback feed keeps history and auto-relaunches'
  $dirU = Join-Path $workRoot 'install-u'
  if ((Install-Silent -Installer $OldInstaller -Directory $dirU) -ne 0) { throw 'old installer failed (scenario 7)' }
  Copy-FixtureInto -Fixture $fixtureUpdate -DataDir (Join-Path $dirU 'data')
  $oldAppUpdateYml = Join-Path $dirU 'resources\app-update.yml'
  $cacheDirLine = ''
  if (Test-Path $oldAppUpdateYml) {
    $cacheMatch = Get-Content $oldAppUpdateYml | Select-String -Pattern '^updaterCacheDirName:'
    if ($cacheMatch) { $cacheDirLine = $cacheMatch.Line }
  }
  [IO.File]::WriteAllText($oldAppUpdateYml, "provider: generic`nurl: http://127.0.0.1:$FeedPort/`n$cacheDirLine")
  # python http.server 的访问日志走 stderr。
  $feedLog = Join-Path $workRoot 'feed-access.log'
  $feedProcess = Start-Process -FilePath $PythonBin `
    -ArgumentList "-m", "http.server", $FeedPort, "--bind", "127.0.0.1", "--directory", $CandidateDist `
    -PassThru -WindowStyle Hidden -RedirectStandardError $feedLog
  $script:FeedProcesses.Add($feedProcess) | Out-Null
  Start-Sleep -Seconds 2
  $driverDir = Join-Path $RepoRoot 'scripts'
  if (-not (Test-Path (Join-Path $driverDir 'node_modules\ws'))) {
    Push-Location $driverDir
    npm install ws --no-save
    Pop-Location
  }

  # 期望值取自候选 win-unpacked 的真实产物（版本 + SHA256），
  # 旧进程退出后安装位的文件必须与此一致。
  $expectedCandidateExe = Join-Path $portableDir $candidateExeName
  $candidateVersion = (Get-Item $expectedCandidateExe).VersionInfo.FileVersion
  $candidateExeSha = Get-FileSha256 $expectedCandidateExe
  $app7 = Start-DesktopApp -ExePath (Join-Path $dirU $candidateExeName) -LogDir (Join-Path $dirU 'logs') -CdpPortValue $CdpPort
  Wait-BackendReady -App $app7 | Out-Null
  # 旧 backend 已实际启动（health ready）：在触发 installer 之前从桌
  # 面日志捕获其 PID；PID 必须真实读到，绝不能把 0 当作「已退出」。
  $oldBackendPid = 0
  $oldLogPath = Join-Path $dirU 'logs\desktop.log'
  $deadline = (Get-Date).AddSeconds(75)
  while ((Get-Date) -lt $deadline -and $oldBackendPid -eq 0) {
    Start-Sleep -Milliseconds 800
    if (Test-Path $oldLogPath) {
      $match = Select-String -Path $oldLogPath -Pattern '\[backend\] spawned pid=(\d+)' | Select-Object -Last 1
      if ($match) { $oldBackendPid = [int]$match.Matches[0].Groups[1].Value }
    }
  }
  if ($oldBackendPid -eq 0) { throw 'scenario 7 failed to capture the old backend pid after backend ready' }
  # 触发时刻：之后一切 desktop.log 行的时间戳晚于它才算新实例写入。
  # （锁定的旧 NSIS uninstaller 会删除整个旧安装包括日志——新文件
  # 通常只有一行 port 行，行数比较恒不可靠，必须按真实时间戳判定。）
  $logPath = Join-Path $dirU 'logs\desktop.log'
  $updateTriggeredAt = [DateTimeOffset]::UtcNow
  & $NodeBin (Join-Path $driverDir 'accept-desktop-update-driver.js') --port $CdpPort --action install --timeout 180000
  if ($LASTEXITCODE -ne 0) { throw 'scenario 7 update driver failed' }
  # 等待旧 Electron 与旧 backend 自然退出（不做任何清理/重启）。
  $deadline = (Get-Date).AddSeconds(240)
  $oldExited = $false
  while ((Get-Date) -lt $deadline) {
    $appGone = $app7.Process.HasExited
    $backendGone = $null -eq (Get-Process -Id $oldBackendPid -ErrorAction SilentlyContinue)
    if ($appGone -and $backendGone) { $oldExited = $true; break }
    Start-Sleep -Seconds 3
  }
  if (-not $oldExited) { throw 'scenario 7 old app/backend never exited after install request' }
  Write-Host "scenario 7 old app (pid $($app7.Process.Id)) and backend (pid $oldBackendPid) both exited"
  # 安装位 exe 必须等于候选产物（hash+version）。安装期间 exe 可能
  # 尚未出现：用字面规范路径（GetFullPath）而不是 Resolve-Path，
  # 在有界哈希轮询期间逐次测试存在性。自动观察期间不做任何
  # Stop-TrackedProcesses（避免误杀新自动启动的 backend）。
  $candidateExeFull = [IO.Path]::GetFullPath((Join-Path $dirU $candidateExeName))
  $installedShaDeadline = (Get-Date).AddSeconds(120)
  $installedShaNow = '<absent>'
  while ((Get-Date) -lt $installedShaDeadline) {
    Start-Sleep -Seconds 3
    if (Test-Path $candidateExeFull) {
      $installedShaNow = Get-FileSha256 $candidateExeFull
      if ($installedShaNow -eq $candidateExeSha) { break }
    }
  }
  if ($installedShaNow -ne $candidateExeSha) {
    throw 'scenario 7 installed exe hash never matched the candidate win-unpacked exe'
  }
  # 轮询真实自动重启的新主进程 PID（不由本脚本创建被断言的进程）；
  # 排除 --type= 的 Chromium 子进程（renderer/gpu 等同路径同名），
  # 只认 Electron 主进程。
  $autoRelaunchPid = 0
  while ((Get-Date) -lt $deadline -and $autoRelaunchPid -eq 0) {
    Start-Sleep -Seconds 3
    $relaunchProcess = Get-CimInstance Win32_Process -Filter "Name = '$candidateExeName'" -ErrorAction SilentlyContinue |
      Where-Object {
        $_.ProcessId -ne $app7.Process.Id -and
        $_.ExecutablePath -eq $candidateExeFull -and
        $_.CommandLine -notmatch '--type='
      } |
      Select-Object -First 1
    if ($relaunchProcess) { $autoRelaunchPid = [int]$relaunchProcess.ProcessId }
  }
  if ($autoRelaunchPid -eq 0) { throw 'scenario 7 candidate did not auto-relaunch (no new main-process PID with candidate path)' }
  $script:DesktopProcesses.Add(@{ Process = (Get-Process -Id $autoRelaunchPid -ErrorAction SilentlyContinue); ExePath = $candidateExeFull }) | Out-Null
  Write-Host "scenario 7 auto-relaunch verified: main-process pid $autoRelaunchPid sha-matched candidate version $candidateVersion"
  # 新 backend 的 PID 同样按真实日志时间戳从触发后的新日志读取，并
  # 验证它与旧 backend PID 确实不同。
  $newBackendPid = 0
  $pidDeadline = (Get-Date).AddSeconds(75)
  while ((Get-Date) -lt $pidDeadline -and $newBackendPid -eq 0) {
    Start-Sleep -Milliseconds 800
    if (Test-Path $logPath) {
      foreach ($logLine in @(Get-Content $logPath)) {
        if ($logLine -match '^\[([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z)\] .*\[backend\] spawned pid=(\d+)') {
          try {
            $lineStamp = [DateTimeOffset]::Parse($Matches[1], [Globalization.CultureInfo]::InvariantCulture)
            if ($lineStamp -gt $updateTriggeredAt) {
              $newBackendPid = [int]$Matches[2]
            }
          } catch {
          }
        }
      }
    }
  }
  if ($newBackendPid -eq 0) { throw 'scenario 7 auto-relaunched app reported no post-trigger backend pid' }
  if ($newBackendPid -eq $oldBackendPid) { throw 'scenario 7 new backend pid equals the old backend pid' }
  Write-Host "scenario 7 new backend pid $newBackendPid (old was $oldBackendPid)"
  # 新实例端口按真实日志时间戳判定（App 的 Using port 行自带 ISO
  # 时间戳）：只接受触发时刻之后写入的行，与旧/被替换日志无关。
  $portDeadline = (Get-Date).AddSeconds(75)
  $autoPort = 0
  while ((Get-Date) -lt $portDeadline -and $autoPort -eq 0) {
    Start-Sleep -Milliseconds 800
    if (Test-Path $logPath) {
      foreach ($logLine in @(Get-Content $logPath)) {
        if ($logLine -match '^\[([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z)\] .*Using port (\d+)') {
          try {
            $lineStamp = [DateTimeOffset]::Parse($Matches[1], [Globalization.CultureInfo]::InvariantCulture)
            if ($lineStamp -gt $updateTriggeredAt) {
              $autoPort = [int]$Matches[2]
            }
          } catch {
          }
        }
      }
    }
  }
  if ($autoPort -eq 0) { throw 'scenario 7 auto-relaunched app reported no post-trigger backend port' }
  # 新 backend 真实就绪（health）后才做 IDs 断言。
  Wait-BackendReady -App @{ Port = $autoPort } | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $autoPort) -Expected $fixtureUpdate.Ids -Label 'scenario 7 auto-relaunch ids'
  # archive 在真实重启后仍在。
  if (-not (Test-Path $archiveRoot)) { throw 'scenario 7 durable archive missing after auto-relaunch' }
  $feedLogText = Get-Content $feedLog -Raw
  if ($feedLogText -notmatch 'latest\.yml') { throw 'scenario 7 feed log has no latest.yml GET' }
  if ($feedLogText -notmatch 'daily-stock-analysis-windows-installer-') { throw 'scenario 7 feed log has no installer GET' }
  # 独立的 deliberate restart 测试：先用 Stop-TrackedProcesses 清掉已
  # 验证的自动重启实例（只杀 Electron 会留下同路径 backend，与下一
  # 个实例构成两个写同一库的进程），再手动启动一轮，两轮 IDs 必须
  # 一致（真实重启持久性）。深研/基本面三路渲染不在本场景运行：此
  # 实例按正常 updater 环境使用空 profile（Agent 关闭，API 会 400），
  # 独立包验证在 workflow 三路步骤内完成。
  Stop-TrackedProcesses
  Start-Sleep -Seconds 3
  $deliberate = Start-DesktopApp -ExePath $candidateExeFull -LogDir (Join-Path $dirU 'logs')
  Wait-BackendReady -App $deliberate | Out-Null
  Assert-IdsEqual -Actual (Get-HistoryIds -Port $deliberate.Port) -Expected $fixtureUpdate.Ids -Label 'scenario 7 deliberate restart ids'
  Write-Host 'scenario 7 OK (auto-relaunch verified with fresh pid/port, feed GETs recorded, both restart ids kept)'
  Stop-TrackedProcesses
  $script:Results['scenario7'] = 'pass (three-route moved to the dedicated conditional workflow step)'

  # 白名单证据：只写身份/状态摘要 JSON（无任何库/凭据材料）。
  $evidence = @{
    results = $script:Results
    candidateVersion = $candidateVersion
    fixtures = @(
      @{ stem = 'oldacc'; ids = $fixtureOld.Ids }
      @{ stem = 'tgacc'; ids = $fixtureTarget.Ids }
      @{ stem = 'bacc'; ids = $fixtureB.Ids }
      @{ stem = 'updacc'; ids = $fixtureUpdate.Ids }
    )
  }
  $evidencePath = Join-Path $EvidenceDir ("dsa-accept-evidence-" + [guid]::NewGuid().ToString('N') + '.json')
  $evidence | ConvertTo-Json -Depth 5 | Set-Content $evidencePath -Encoding UTF8
  Write-Host "evidence written: $evidencePath"
} finally {
  Stop-TrackedProcesses
}

Write-Host ($script:Results | ConvertTo-Json)
Write-Host 'ALL SCENARIOS PASSED'
