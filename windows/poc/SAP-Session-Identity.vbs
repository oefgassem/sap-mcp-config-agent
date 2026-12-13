Option Explicit
Dim sap, engine, conn, sess, i, j
On Error Resume Next
Set sap = GetObject("SAPGUI")
If Err.Number <> 0 Then Fail "Cannot attach. Run inside the Windows desktop where SAP GUI is open."
Err.Clear
Set engine = sap.GetScriptingEngine
If Err.Number <> 0 Then Fail "Scripting engine unavailable or attachment declined."
On Error GoTo 0
WScript.Echo "Read-only SAP session identity check"
WScript.Echo "Connections: " & engine.Children.Count
For i = 0 To engine.Children.Count - 1
  Set conn = engine.Children(CLng(i))
  If conn.DisabledByServer Then
    WScript.Echo "Connection " & i & ": scripting disabled."
  Else
    On Error Resume Next
    Err.Clear
    j = conn.Children.Count
    If Err.Number <> 0 Then Fail "Cannot read session collection."
    On Error GoTo 0
    For j = 0 To conn.Children.Count - 1
      Set sess = conn.Children(CLng(j))
      If sess.Busy Then
        WScript.Echo "Connection " & i & ", session " & j & ": busy; skipped."
      Else
        On Error Resume Next
        Err.Clear
        WScript.Echo "Connection " & i & ", session " & j
        WScript.Echo "System ID: [" & CStr(sess.Info.SystemName) & "]"
        WScript.Echo "Client:    [" & CStr(sess.Info.Client) & "]"
        If Err.Number <> 0 Then Fail "Cannot read session identity."
        On Error GoTo 0
      End If
    Next
  End If
Next
WScript.Echo "Done. No SAP navigation or changes performed."
Sub Fail(message)
  WScript.Echo "STOP: " & message
  WScript.Quit 1
End Sub
