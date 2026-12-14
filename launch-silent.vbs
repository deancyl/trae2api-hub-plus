Option Explicit
' Pure ASCII, no BOM: silent background launcher (gateway + system tray)
Dim fso, shell, env, dir, shortDir, pyExe, port, healthUrl, ok, i
Dim trayExe, buildPs1

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
Set env = shell.Environment("PROCESS")

dir = fso.GetParentFolderName(WScript.ScriptFullName)
shortDir = fso.GetFolder(dir).ShortPath
shell.CurrentDirectory = dir

port = "8791"
healthUrl = "http://127.0.0.1:" & port & "/health"

If env("TRAE_BRIDGE_MODE") = "" Then env("TRAE_BRIDGE_MODE") = "auto"
If env("TRAE_BRIDGE_PROJECT") = "" Then env("TRAE_BRIDGE_PROJECT") = "demo"

Function IsHealthy(url)
    On Error Resume Next
    Dim http
    Set http = CreateObject("WinHttp.WinHttpRequest.5.1")
    http.SetTimeouts 400, 400, 400, 600
    http.Open "GET", url, False
    http.Send
    If Err.Number = 0 And http.Status = 200 Then
        IsHealthy = (InStr(http.ResponseText, "trae2api-hub") > 0)
    Else
        IsHealthy = False
    End If
    Err.Clear
    On Error GoTo 0
End Function

Function FindPython(baseDir)
    Dim p, localApp, vers, v
    p = baseDir & "\python\python.exe"
    If fso.FileExists(p) Then
        FindPython = fso.GetFile(p).ShortPath
        Exit Function
    End If
    localApp = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%")
    vers = Array("Python313", "Python312", "Python311", "Python310")
    For Each v In vers
        p = localApp & "\Programs\Python\" & v & "\python.exe"
        If fso.FileExists(p) Then
            FindPython = fso.GetFile(p).ShortPath
            Exit Function
        End If
    Next
    FindPython = "py -3"
End Function

ok = IsHealthy(healthUrl)
If Not ok Then
    pyExe = FindPython(dir)
    shell.Run pyExe & " -u -X faulthandler " & shortDir & "\trae_proxy.py --port " & port, 0, False
    For i = 1 To 20
        WScript.Sleep 250
        If IsHealthy(healthUrl) Then
            ok = True
            Exit For
        End If
    Next
End If

trayExe = dir & "\data\Trae2APIHubTray.exe"
buildPs1 = shortDir & "\tools\tray\build_tray.ps1"
If Not fso.FileExists(trayExe) And fso.FileExists(buildPs1) Then
    shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File " & buildPs1, 0, True
End If
If fso.FileExists(trayExe) Then
    shell.Run fso.GetFile(trayExe).ShortPath & " --hub-dir " & shortDir & " --port " & port, 0, False
End If
