param(
  [switch]$KeepTray
)

$stoppedAny = $false

$procs = Get-CimInstance Win32_Process | Where-Object {
  ($_.Name -like "python*") -and ($_.CommandLine -like "*trae_proxy.py*")
}
foreach ($p in $procs) {
  Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
  Write-Host "Stopped Trae2API-Hub PID $($p.ProcessId)"
  $stoppedAny = $true
}

if (-not $KeepTray) {
  $trays = Get-Process -Name "Trae2APIHubTray" -ErrorAction SilentlyContinue
  foreach ($t in $trays) {
    Stop-Process -Id $t.Id -Force -ErrorAction SilentlyContinue
    Write-Host "Stopped Trae2APIHubTray PID $($t.Id)"
    $stoppedAny = $true
  }
}

if (-not $stoppedAny) {
  Write-Host "Trae2API-Hub is not running."
}
