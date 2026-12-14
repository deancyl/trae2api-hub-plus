param(
  [string]$ShortcutName = "Trae2API-Hub",
  [switch]$EnableAutoStart
)

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$vbs = Join-Path $here "launch-gui.vbs"
$silentVbs = Join-Path $here "launch-silent.vbs"
if (-not (Test-Path $vbs)) {
  throw "Launcher not found: $vbs"
}

$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop "$ShortcutName.lnk"

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($lnkPath)
$sc.TargetPath = "$env:SystemRoot\System32\wscript.exe"
$sc.Arguments = "`"$vbs`""
$sc.WorkingDirectory = $here
$sc.Description = "Trae2API-Hub Gateway, System Tray & Dashboard"

$traeIcon = Join-Path $env:LOCALAPPDATA "Programs\Trae CN\Trae CN.exe"
if (Test-Path $traeIcon) {
  $sc.IconLocation = "$traeIcon,0"
} else {
  $sc.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,13"
}

$sc.Save()
Write-Host "Desktop shortcut created: $lnkPath"

if ($EnableAutoStart -and (Test-Path $silentVbs)) {
  $startup = [Environment]::GetFolderPath("Startup")
  $startupLnk = Join-Path $startup "$ShortcutName.lnk"
  $sc2 = $wsh.CreateShortcut($startupLnk)
  $sc2.TargetPath = "$env:SystemRoot\System32\wscript.exe"
  $sc2.Arguments = "`"$silentVbs`""
  $sc2.WorkingDirectory = $here
  $sc2.WindowStyle = 7
  $sc2.Description = "Trae2API-Hub Silent Background & System Tray"
  $sc2.IconLocation = $sc.IconLocation
  $sc2.Save()
  Write-Host "Startup shortcut created: $startupLnk"
}
