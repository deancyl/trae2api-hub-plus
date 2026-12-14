Option Explicit
' Pure ASCII, no BOM: unified Trae2API-Hub launcher & GUI activator
Dim fso, shell, env, dir, shortDir, pyExe, cand, port, healthUrl, ok, i
Dim edgeExe, chromeExe, profileDir, appUrl

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
Set env = shell.Environment("PROCESS")

dir = fso.GetParentFolderName(WScript.ScriptFullName)
shortDir = fso.GetFolder(dir).ShortPath
shell.CurrentDirectory = dir

port = "8791"
healthUrl = "http://127.0.0.1:" & port & "/health"
appUrl = "http://127.0.0.1:" & port & "/"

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

Function FindBrowser(relPaths)
    Dim roots, r, rel, full
    roots = Array( _
        shell.ExpandEnvironmentStrings("%ProgramFiles(x86)%"), _
        shell.ExpandEnvironmentStrings("%ProgramFiles%"), _
        shell.ExpandEnvironmentStrings("%LOCALAPPDATA%") _
    )
    For Each r In roots
        If r <> "" And Left(r, 1) <> "%" Then
            For Each rel In relPaths
                full = r & "\" & rel
                If fso.FileExists(full) Then
                    FindBrowser = fso.GetFile(full).ShortPath
                    Exit Function
                End If
            Next
        End If
    Next
    FindBrowser = ""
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

If Not ok Then
    MsgBox "Trae2API-Hub failed to start on port " & port & ".", 16, "Trae2API-Hub"
    WScript.Quit 1
End If

profileDir = shortDir & "\data\gui-profile"
If Not fso.FolderExists(shortDir & "\data") Then fso.CreateFolder(shortDir & "\data")
If Not fso.FolderExists(profileDir) Then fso.CreateFolder(profileDir)

Dim trayExe, buildPs1
trayExe = dir & "\data\Trae2APIHubTray.exe"
buildPs1 = shortDir & "\tools\tray\build_tray.ps1"
If Not fso.FileExists(trayExe) And fso.FileExists(buildPs1) Then
    shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File " & buildPs1, 0, True
End If
If fso.FileExists(trayExe) Then
    shell.Run fso.GetFile(trayExe).ShortPath & " --hub-dir " & shortDir & " --port " & port, 0, False
End If

Dim browserFlags
browserFlags = " --disable-extensions --disable-component-extensions-with-background-pages --no-first-run --no-default-browser-check"

edgeExe = FindBrowser(Array("Microsoft\Edge\Application\msedge.exe"))
If edgeExe <> "" Then
    shell.Run edgeExe & " --app=" & appUrl & " --user-data-dir=" & profileDir & browserFlags, 1, False
Else
    chromeExe = FindBrowser(Array("Google\Chrome\Application\chrome.exe"))
    If chromeExe <> "" Then
        shell.Run chromeExe & " --app=" & appUrl & " --user-data-dir=" & profileDir & browserFlags, 1, False
    Else
        shell.Run "explorer.exe " & appUrl, 1, False
    End If
End If
