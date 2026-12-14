param(
  [string]$TraeExe = "",
  [int]$Port = 9335,
  [string]$Workspace = ""
)

if (-not $TraeExe) {
  $candidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Trae CN\Trae CN.exe"),
    (Join-Path $env:ProgramFiles "Trae CN\Trae CN.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Trae CN\Trae CN.exe")
  )
  foreach ($c in $candidates) {
    if ($c -and (Test-Path $c)) { $TraeExe = $c; break }
  }
}

if (-not $TraeExe -or -not (Test-Path $TraeExe)) {
  throw "Trae CN.exe not found. Pass -TraeExe '<path>' explicitly."
}

$argList = @("--remote-debugging-port=$Port", "--remote-allow-origins=*")
if ($Workspace) {
  $argList += $Workspace
}

Start-Process -FilePath $TraeExe -ArgumentList $argList
Write-Host "Trae CN launched with CDP on $Port ($TraeExe) Workspace='$Workspace'"
