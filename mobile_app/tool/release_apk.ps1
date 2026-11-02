# 手机端 release APK 一条命令发布到本地 dist/（按 ABI 拆分）
#
#   powershell -ExecutionPolicy Bypass -File mobile_app/tool/release_apk.ps1
#   powershell -ExecutionPolicy Bypass -File mobile_app/tool/release_apk.ps1 -Dist D:\out -NoBuild
#
# 做的事：flutter build apk --release --split-per-abi
#      → 量每个 ABI 包的体积/算 sha256 → 复制成
#        <dist>/StockLoc-mobile-<versionName>-<abi>.apk
#      → 写 <dist>/release-summary.json
#
# 约定：
# - 版本号只从 pubspec.yaml 的 `version:` 读（1.0.8+9 → 1.0.8 / 9），脚本不写版本号。
# - --split-per-abi 会让每个包带 ABI 版本码偏移：versionCode = 1000*abiOrdinal + 9
#   （arm64-v8a=2 → 2009），summary 里记的是包内真实 versionCode。
# - 任一步失败立即以非零码退出；重复执行直接覆盖 dist 里的同名文件和 summary。

param(
    [string]$Dist = "",
    [switch]$NoBuild,
    [string]$Flutter = "flutter"
)

$ErrorActionPreference = "Stop"

function Get-HumanSize([long]$bytes) {
    if ($bytes -ge 1GB) { return "{0:N2} GB" -f ($bytes / 1GB) }
    if ($bytes -ge 1MB) { return "{0:N2} MB" -f ($bytes / 1MB) }
    if ($bytes -ge 1KB) { return "{0:N1} KB" -f ($bytes / 1KB) }
    return "$bytes B"
}

function Resolve-ApkAnalyzer {
    $cmd = Get-Command apkanalyzer -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($sdk in @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT)) {
        if (-not $sdk) { continue }
        $hits = @(Get-ChildItem -Path (Join-Path $sdk "cmdline-tools") -Filter "apkanalyzer.bat" -Recurse -ErrorAction SilentlyContinue |
                  Sort-Object FullName -Descending)
        if ($hits.Count -gt 0) { return $hits[0].FullName }
    }
    return $null
}

# 包内真实 versionCode：拆分包的 code 在 aapt 里已经带 ABI 偏移，只能读出来不能算
function Get-ApkVersionCode([string]$apk, [string]$apkanalyzer) {
    if (-not $apkanalyzer) { return $null }
    $code = & $apkanalyzer manifest version-code $apk 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    $text = ($code | Out-String).Trim()
    if ($text -match '^\d+$') { return [int]$text }
    return $null
}

$MobileDir = Split-Path $PSScriptRoot -Parent
$Pubspec = Join-Path $MobileDir "pubspec.yaml"
if (-not (Test-Path $Pubspec)) { throw "pubspec.yaml 不在 $MobileDir" }

$versionLine = Select-String -Path $Pubspec -Pattern '^version:\s*(\S+)' | Select-Object -First 1
if (-not $versionLine) { throw "pubspec.yaml 里没有 version:" }
$versionText = $versionLine.Matches[0].Groups[1].Value
if ($versionText -notmatch '^([0-9][^+\s]*)\+(\d+)$') {
    throw "version 必须是 x.y.z+code（当前: $versionText）"
}
$versionName = $Matches[1]
$versionCode = [int]$Matches[2]

if (-not $Dist) { $Dist = Join-Path (Split-Path $MobileDir -Parent) "dist" }
$Dist = [IO.Path]::GetFullPath($Dist)

$Abis = @("arm64-v8a", "armeabi-v7a", "x86_64")

if (-not $NoBuild) {
    Push-Location $MobileDir
    try {
        & $Flutter build apk --release --split-per-abi
        if ($LASTEXITCODE -ne 0) { throw "flutter build apk 失败（exit $LASTEXITCODE）" }
    } finally {
        Pop-Location
    }
}

$outDir = Join-Path $MobileDir "build\app\outputs\flutter-apk"
$apkanalyzer = Resolve-ApkAnalyzer
if (-not $apkanalyzer) { Write-Warning "没找到 apkanalyzer，summary 里的 version_code 会是 null（装 Android cmdline-tools 即可）" }

New-Item -ItemType Directory -Force -Path $Dist | Out-Null

$entries = @()
foreach ($abi in $Abis) {
    $src = Join-Path $outDir "app-$abi-release.apk"
    if (-not (Test-Path $src)) { throw "缺少构建产物：$src" }
    $targetName = "StockLoc-mobile-$versionName-$abi.apk"
    $target = Join-Path $Dist $targetName
    Copy-Item -Path $src -Destination $target -Force
    $hash = (Get-FileHash -Path $target -Algorithm SHA256).Hash.ToLowerInvariant()
    $bytes = (Get-Item $target).Length
    $entries += [ordered]@{
        abi          = $abi
        file         = $targetName
        path         = $target
        bytes        = $bytes
        size         = Get-HumanSize $bytes
        sha256       = $hash
        version_code = Get-ApkVersionCode $target $apkanalyzer
    }
    Write-Host ("{0,-34} {1,10}  {2}" -f $targetName, (Get-HumanSize $bytes), $hash)
}

$summary = [ordered]@{
    built_at     = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    version_name = $versionName
    version_code = $versionCode
    split_per_abi = $true
    apks         = $entries
    total_bytes  = (($entries | ForEach-Object { $_.bytes } | Measure-Object -Sum).Sum)
}
$summaryPath = Join-Path $Dist "release-summary.json"
[IO.File]::WriteAllText($summaryPath, ($summary | ConvertTo-Json -Depth 6), (New-Object System.Text.UTF8Encoding($false)))
Write-Host ("summary: {0}  (全部合计 {1})" -f $summaryPath, (Get-HumanSize $summary.total_bytes))
exit 0
