param(
  [switch]$Force
)
$ErrorActionPreference = 'Stop'

$RootDir = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Src = Join-Path $PSScriptRoot 'Trae2APIHubTray.cs'
$OutDir = Join-Path $RootDir 'data'
$OutExe = Join-Path $OutDir 'Trae2APIHubTray.exe'

if (-not (Test-Path $Src)) {
  throw "Source file not found: $Src"
}
if (-not (Test-Path $OutDir)) {
  New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

$needBuild = $Force -or (-not (Test-Path $OutExe))
if (-not $needBuild) {
  $srcTime = (Get-Item $Src).LastWriteTimeUtc
  $exeTime = (Get-Item $OutExe).LastWriteTimeUtc
  if ($srcTime -gt $exeTime) {
    $needBuild = $true
  }
}

if (-not $needBuild) {
  Write-Output $OutExe
  exit 0
}

$cscCandidates = @(
  "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
  "$env:WINDIR\Microsoft.NET\Framework\v4.0.30319\csc.exe"
)
$csc = $cscCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $csc) {
  throw ".NET Framework csc.exe not found."
}

$refs = @(
  'System.dll',
  'System.Drawing.dll',
  'System.Windows.Forms.dll',
  'System.Web.Extensions.dll',
  'Microsoft.CSharp.dll'
)
$refArgs = $refs | ForEach-Object { "/r:$_" }

& $csc /nologo /target:winexe /optimize+ /utf8output "/out:$OutExe" @refArgs "$Src"
if ($LASTEXITCODE -ne 0) {
  throw "csc.exe failed with exit code $LASTEXITCODE"
}

Write-Output $OutExe
