Option Explicit
' Run manually inside the Windows RDP desktop, as the SAP GUI user.
' No login, credentials, settings changes, exports, or Save actions.
Dim mode, ci, si, sap, engine, conn, sess, i, j, t, deadline
mode = "check"
ci = 0
si = 0
If WScript.Arguments.Count > 0 Then mode = LCase(WScript.Arguments(0))
If mode <> "check" And mode <> "su3" Then StopPoc "Use: check or su3."
If WScript.Arguments.Count <> 0 And WScript.Arguments.Count <> 1 And WScript.Arguments.Count <> 3 Then StopPoc "Use: [check|su3] [connectionIndex sessionIndex]"
If WScript.Arguments.Count = 3 Then
  ci = ParseIndex(WScript.Arguments(1))
  si = ParseIndex(WScript.Arguments(2))
End If
On Error Resume Next
Set sap = GetObject("SAPGUI")
If Err.Number <> 0 Then StopPoc "SAPGUI attachment unavailable. Run inside the logged-in Windows RDP desktop with SAP GUI open."
Err.Clear
Set engine = sap.GetScriptingEngine
If Err.Number <> 0 Then StopPoc "Scripting engine unavailable or access declined. Inspect client scripting settings with your administrator; do not bypass policy."
On Error GoTo 0
If engine.Children.Count = 0 Then StopPoc "No SAP connections found. Log in manually first."
WScript.Echo "Scripting engine attached. Connection count: " & engine.Children.Count
For i = 0 To engine.Children.Count - 1
  Set conn = engine.Children(CLng(i))
  If conn.DisabledByServer Then
    WScript.Echo "Connection " & i & ": scripting disabled by server."
  Else
    On Error Resume Next
    Err.Clear
    j = conn.Children.Count
    If Err.Number <> 0 Then StopPoc "Session access denied or unavailable. Ask your SAP administrator to inspect scripting policy."
    On Error GoTo 0
    WScript.Echo "Connection " & i & ": scripting allowed; session count: " & j
  End If
Next
If mode = "check" Then
  WScript.Echo "CHECK COMPLETE. No transaction opened; no SAP values changed."
  WScript.Quit 0
End If
If WScript.Arguments.Count <> 3 Then
  If engine.Children.Count <> 1 Then StopPoc "Multiple connections: supply explicit connection and session indexes."
End If
If ci >= engine.Children.Count Then StopPoc "Connection index out of range."
Set conn = engine.Children(CLng(ci))
If conn.DisabledByServer Then StopPoc "Server scripting disabled. Stop and contact your administrator."
If WScript.Arguments.Count <> 3 Then
  If conn.Children.Count <> 1 Then StopPoc "Expected one session: supply explicit indexes from check output."
End If
If si >= conn.Children.Count Then StopPoc "Session index out of range."
Set sess = conn.Children(CLng(si))
If sess.Busy Then StopPoc "SAP session busy. Try again after it is idle."
If sess.Children.Count <> 1 Then StopPoc "SAP has additional windows/dialogs. Resolve them manually first."
t = UCase(sess.Info.Transaction)
If t <> "SESSION_MANAGER" And t <> "S000" Then StopPoc "Return the selected sandbox session to SAP Easy Access manually first."
WScript.Echo "Target connection " & ci & ", session " & si & "; current transaction: " & t
WScript.Echo "Open SU3 for viewing only? No fields will be edited or saved."
WScript.StdOut.Write "Type OPEN SU3 to continue: "
If WScript.StdIn.ReadLine <> "OPEN SU3" Then StopPoc "Cancelled."
' Recheck before navigation; /n is allowed only from idle Easy Access.
If sess.Busy Then StopPoc "Session became busy."
If sess.Children.Count <> 1 Then StopPoc "A dialog appeared."
t = UCase(sess.Info.Transaction)
If t <> "SESSION_MANAGER" And t <> "S000" Then StopPoc "Session moved away from Easy Access."
On Error Resume Next
Err.Clear
sess.FindById("wnd[0]/tbar[0]/okcd").Text = "/nSU3"
sess.FindById("wnd[0]").SendVKey 0
If Err.Number <> 0 Then StopPoc "SU3 navigation failed or scripting is restricted. Do not change security policy; ask your administrator."
On Error GoTo 0
deadline = DateAdd("s", 15, Now)
Do While sess.Busy
  If Now >= deadline Then StopPoc "SAP still busy after 15 seconds. Inspect it manually; no further actions taken."
  WScript.Sleep 200
Loop
If sess.Children.Count <> 1 Then StopPoc "SAP opened a dialog. Inspect it manually; no further actions taken."
If UCase(sess.Info.Transaction) <> "SU3" Then StopPoc "SU3 was not confirmed. Inspect SAP authorization/status manually."
WScript.Echo "PASS: SU3 opened. No user fields read, edited, exported, or saved."
WScript.Quit 0

Sub StopPoc(message)
  WScript.Echo "STOP: " & message
  WScript.Quit 1
End Sub

Function ParseIndex(value)
  Dim re
  Set re = New RegExp
  re.Pattern = "^[0-9]{1,3}$"
  If Not re.Test(value) Then StopPoc "Indexes must be nonnegative integers (0-999)."
  ParseIndex = CLng(value)
End Function
