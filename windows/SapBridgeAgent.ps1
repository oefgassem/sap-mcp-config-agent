#requires -Version 5.1
<#
.SYNOPSIS
  SAP GUI bridge agent. Runs inside the interactive Windows RDP session, next
  to an SAP GUI that you logged on to yourself.

.DESCRIPTION
  Polls <BridgeRoot>\inbox for HMAC-signed JSON commands written by the
  MCP server on your computer, runs a fixed set of SAP GUI Scripting operations against the
  already authenticated session and writes signed JSON results to
  <BridgeRoot>\outbox.

  It never logs on, never handles passwords, never changes SAP GUI or
  Windows security settings, refuses transport, user and code-execution
  transactions on its own and refuses buttons labelled release/import. Every
  command is checked again for system ID and client before it runs.

.EXAMPLE
  powershell.exe -NoProfile -STA -File .\SapBridgeAgent.ps1 -AllowedSystems 'S4D/100'
#>
[CmdletBinding()]
param(
    [string]$BridgeRoot = '\\tsclient\SapBridge',
    [string]$KeyPath = (Join-Path $env:LOCALAPPDATA 'SapBridge\bridge.key'),
    [string]$StateDir = (Join-Path $env:LOCALAPPDATA 'SapBridge\state'),
    # Local allowlist ("SID/CLIENT"). Empty = rely on the server allowlist only.
    [string[]]$AllowedSystems = @(),
    [int]$PollMs = 300,
    [int]$HeartbeatSeconds = 5,
    [int]$MaxTreeNodes = 3000,
    [switch]$Once
)

Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$ConfirmPreference = 'None'
# Files on \\tsclient are touched only through System.IO: PowerShell's own
# Remove-Item/Move-Item report redirected files as "having children" and stop
# to ask for confirmation, which hangs an unattended agent.
$script:AgentVersion = '0.3.6'
$script:Engine = $null
$script:Ledger = @{}
$script:Seen = @{}
$script:SeenFiles = @{}

# Agent-side hard limits, independent of the server policy.
$script:HardDenyTcodes = @('STMS', 'STMS_IMPORT', 'STMS_QA', 'SE01', 'SE03', 'SE09', 'SE10', 'SCC1', 'SCC4', 'SCC5',
    'SU01', 'SU10', 'PFCG', 'RZ10', 'RZ11', 'SE38', 'SA38', 'SE37', 'SE24', 'SE80', 'SM59', 'SM49', 'SM69')
$script:HardDenyText = '(?i)releas|freigeb|\bimport'
$script:AllowedVKeys = @(0, 1, 2, 3, 4, 8, 11, 12, 15, 71, 80, 81, 82, 83)
$script:EasyAccess = @('SESSION_MANAGER', 'S000', 'SMEN')
$script:TextTypes = @('GuiTextField', 'GuiCTextField')
$script:BatchOps = @('control.focus', 'control.set_text', 'control.set_checkbox', 'control.set_combo', 'control.select', 'control.press', 'session.send_vkey', 'screen.tree', 'grid.read', 'control.read', 'screen.hardcopy')
$script:NextSeq = 0

# Overridable for tests (Pester replaces this with a fake engine).
$script:EngineFactory = {
    Add-Type -AssemblyName Microsoft.VisualBasic
    try { $gui = [Microsoft.VisualBasic.Interaction]::GetObject('SAPGUI') }
    catch { throw (New-AgentError 'SAPGUI_NOT_RUNNING' 'SAP GUI is not reachable from this desktop session (not running, other user/elevation, or attachment declined).') }
    try { return (Invoke-SapMethod $gui 'GetScriptingEngine') }
    catch { throw (New-AgentError 'SCRIPTING_UNAVAILABLE' 'Scripting engine unavailable. Check SAP GUI options with your administrator; do not change security settings.') }
}

# ---------------------------------------------------------------- errors
function New-AgentError([string]$Code, [string]$Message) {
    $e = New-Object System.Exception $Message
    $e.Data['code'] = $Code
    return $e
}

function Get-ErrorInfo($ErrorRecord) {
    $ex = $ErrorRecord.Exception
    while ($ex.InnerException -and -not $ex.Data.Contains('code')) { $ex = $ex.InnerException }
    $code = if ($ex.Data.Contains('code')) { $ex.Data['code'] } else { 'SAP_ERROR' }
    return [ordered]@{ code = $code; message = $ex.Message }
}

# ---------------------------------------------------------------- COM access
# SAP GUI objects arrive as late-bound System.__ComObject; InvokeMember is the
# reliable way to reach them from Windows PowerShell. Plain PS objects (used by
# the tests) are accessed directly.
function Get-SapProp($Obj, [string]$Name, [object[]]$Index = $null) {
    if ($null -eq $Obj) { return $null }
    if ($Obj -is [System.__ComObject]) {
        try { $v = [System.__ComObject].InvokeMember($Name, [System.Reflection.BindingFlags]::GetProperty, $null, $Obj, $Index) }
        catch { throw (New-AgentError 'COM_ERROR' "Reading '$Name' failed: $(Get-InnerMessage $_)") }
        # -NoEnumerate: otherwise PowerShell unrolls SAP collections (a Children
        # collection with one connection would come back as the connection itself).
        Write-Output -NoEnumerate $v
        return
    }
    if ($null -ne $Index) { return $Obj.$Name.PSObject.Methods['ElementAt'].Invoke($Index) }
    Write-Output -NoEnumerate $Obj.$Name
}

function Set-SapProp($Obj, [string]$Name, $Value) {
    if ($Obj -is [System.__ComObject]) {
        try { [void][System.__ComObject].InvokeMember($Name, [System.Reflection.BindingFlags]::SetProperty, $null, $Obj, @($Value)) }
        catch { throw (New-AgentError 'COM_ERROR' "Setting '$Name' failed: $(Get-InnerMessage $_)") }
        return
    }
    $Obj.$Name = $Value
}

function Invoke-SapMethod($Obj, [string]$Name, [object[]]$Params = @()) {
    if ($Obj -is [System.__ComObject]) {
        try { $v = [System.__ComObject].InvokeMember($Name, [System.Reflection.BindingFlags]::InvokeMethod, $null, $Obj, $Params) }
        catch { throw (New-AgentError 'COM_ERROR' "Calling '$Name' failed: $(Get-InnerMessage $_)") }
        Write-Output -NoEnumerate $v
        return
    }
    Write-Output -NoEnumerate ($Obj.PSObject.Methods[$Name].Invoke($Params))
}

function Get-InnerMessage($ErrorRecord) {
    $ex = $ErrorRecord.Exception
    while ($ex.InnerException) { $ex = $ex.InnerException }
    return $ex.Message
}

function Get-SapPropSafe($Obj, [string]$Name, $Default = $null) {
    try { $v = Get-SapProp $Obj $Name } catch { return $Default }
    if ($null -eq $v) { return $Default }
    Write-Output -NoEnumerate $v
}

$script:IndexMode = $null

function Get-IndexedItem($Coll, [int]$I, $Owner = $null) {
    # SAP GUI versions differ in which indexer IDispatch exposes (ElementAt, Item,
    # the default member, or Children(i) on the owner). Try them once, then stick
    # with the one that works. Indexes are Int32 (VT_I4): the proof of concept
    # failed with "Bad index type" until they were CLng.
    $all = @('ElementAt', 'Item', 'Default', 'Children')
    $modes = if ($script:IndexMode) { @($script:IndexMode) + @($all | Where-Object { $_ -ne $script:IndexMode }) } else { $all }
    $last = $null
    foreach ($m in $modes) {
        if ($m -eq 'Children' -and $null -eq $Owner) { continue }
        try {
            $el = switch ($m) {
                'ElementAt' { Invoke-SapMethod $Coll 'ElementAt' @([int]$I) }
                'Item' { Invoke-SapMethod $Coll 'Item' @([int]$I) }
                'Default' { [System.__ComObject].InvokeMember('[DISPID=0]', [System.Reflection.BindingFlags]::InvokeMethod -bor [System.Reflection.BindingFlags]::GetProperty, $null, $Coll, @([int]$I)) }
                'Children' { Get-SapProp $Owner 'Children' @([int]$I) }
            }
            if ($null -ne $el) {
                if (-not $script:IndexMode -and $m -ne 'Children') { $script:IndexMode = $m; Write-AgentLog "collection index mode: $m" }
                return $el
            }
        } catch { $last = $_ }
    }
    if ($last) { throw $last }
    throw (New-AgentError 'COM_ERROR' "No element $I")
}

function Get-ChildList($Obj) {
    $list = New-Object System.Collections.ArrayList
    $coll = Get-SapProp $Obj 'Children'
    if ($null -eq $coll) { return , @() }
    $n = [int](Get-SapProp $coll 'Count')
    for ($i = 0; $i -lt $n; $i++) { [void]$list.Add((Get-IndexedItem $coll $i $Obj)) }
    return , $list.ToArray()
}

function Get-RelId([string]$Id) { return ($Id -replace '^.*?/ses\[\d+\]/', '') }

function Get-Arg($ArgsObj, [string]$Name, $Default = $null) {
    if ($null -eq $ArgsObj) { return $Default }
    $p = $ArgsObj.PSObject.Properties[$Name]
    if ($null -eq $p -or $null -eq $p.Value) { return $Default }
    return $p.Value
}

# ---------------------------------------------------------------- crypto / files
function Read-BridgeKey([string]$Path) {
    $hex = (Get-Content -LiteralPath $Path -Raw).Trim()
    if ($hex.Length -lt 64 -or $hex -notmatch '^[0-9a-fA-F]+$') { throw 'Bridge key must be 64+ hex characters.' }
    $bytes = New-Object byte[] ($hex.Length / 2)
    for ($i = 0; $i -lt $bytes.Length; $i++) { $bytes[$i] = [Convert]::ToByte($hex.Substring($i * 2, 2), 16) }
    return , $bytes
}

function Get-HmacHex([byte[]]$Key, [byte[]]$Data) {
    $h = New-Object System.Security.Cryptography.HMACSHA256 (, $Key)
    try { return (-join ($h.ComputeHash($Data) | ForEach-Object { $_.ToString('x2') })) } finally { $h.Dispose() }
}

function Test-FixedTimeEqual([string]$A, [string]$B) {
    if ($A.Length -ne $B.Length) { return $false }
    $diff = 0
    for ($i = 0; $i -lt $A.Length; $i++) { $diff = $diff -bor ([int][char]$A[$i] -bxor [int][char]$B[$i]) }
    return $diff -eq 0
}

function ConvertFrom-Envelope([string]$Text, [byte[]]$Key) {
    $env = $Text | ConvertFrom-Json
    $raw = [Convert]::FromBase64String([string]$env.payload)
    $mac = Get-HmacHex $Key $raw
    if (-not (Test-FixedTimeEqual $mac ([string]$env.hmac).ToLowerInvariant())) {
        throw (New-AgentError 'BAD_SIGNATURE' 'HMAC verification failed')
    }
    return ([System.Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json)
}

function ConvertTo-Envelope($Obj, [byte[]]$Key) {
    $json = $Obj | ConvertTo-Json -Depth 40 -Compress
    $raw = [System.Text.Encoding]::UTF8.GetBytes($json)
    return ([ordered]@{ v = 1; payload = [Convert]::ToBase64String($raw); hmac = (Get-HmacHex $Key $raw) } | ConvertTo-Json -Compress)
}

function Write-ShareFile([string]$Path, [string]$Text) {
    # Over RDP redirection, deleting or renaming files on \\tsclient takes seconds
    # to become visible, while creating files is immediate. So the agent only ever
    # creates files there; the MCP server side reads (retrying partial JSON) and cleans up.
    [System.IO.File]::WriteAllText($Path, $Text, (New-Object System.Text.UTF8Encoding $false))
}

function Get-UtcStamp { return (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fff'+00:00'") }

function Write-AgentLog([string]$Message) {
    $line = "$(Get-UtcStamp) $Message"
    Write-Host $line
    try { Add-Content -LiteralPath (Join-Path $StateDir 'agent.log') -Value $line -Encoding UTF8 } catch { }
}

# ---------------------------------------------------------------- ledger
function Initialize-Ledger {
    $script:LedgerPath = Join-Path $StateDir 'ledger.jsonl'
    $script:Ledger = @{}
    if (Test-Path -LiteralPath $script:LedgerPath) {
        foreach ($line in [System.IO.File]::ReadAllLines($script:LedgerPath)) {
            if ($line.Trim()) { $e = $line | ConvertFrom-Json; $script:Ledger[$e.command_id] = $e }
        }
    }
}

function Add-LedgerEntry($Entry) {
    $line = ($Entry | ConvertTo-Json -Depth 40 -Compress)
    [System.IO.File]::AppendAllText($script:LedgerPath, $line + "`n", (New-Object System.Text.UTF8Encoding $false))
    $script:Ledger[$Entry.command_id] = ($line | ConvertFrom-Json)
}

# ---------------------------------------------------------------- SAP session
function Get-SapEngine {
    if ($null -ne $script:Engine) {
        try { [void](Get-SapProp (Get-SapProp $script:Engine 'Children') 'Count'); return $script:Engine } catch { $script:Engine = $null }
    }
    $script:Engine = & $script:EngineFactory
    return $script:Engine
}

function Get-SessionInfo($Ses) {
    $info = Get-SapProp $Ses 'Info'
    $out = [ordered]@{}
    foreach ($pair in @(@('system', 'SystemName'), @('client', 'Client'), @('user', 'User'), @('language', 'Language'),
            @('transaction', 'Transaction'), @('program', 'Program'), @('screen', 'ScreenNumber'),
            @('session_number', 'SessionNumber'), @('read_only_scripting', 'ScriptingModeReadOnly'))) {
        $v = Get-SapPropSafe $info $pair[1]
        $out[$pair[0]] = if ($null -eq $v) { $null } elseif ($v -is [bool]) { $v } else { ([string]$v).Trim() }
    }
    return $out
}

function Wait-SapIdle($Ses, [datetime]$Deadline) {
    while ([bool](Get-SapProp $Ses 'Busy')) {
        if ((Get-Date) -ge $Deadline) { throw (New-AgentError 'TIMEOUT_BUSY' 'SAP stayed busy past the command timeout. No further action taken.') }
        Start-Sleep -Milliseconds 100
    }
}

function Resolve-Session($Target, [datetime]$Deadline) {
    $engine = Get-SapEngine
    $conns = Get-ChildList $engine
    if ($Target.connection -ge $conns.Count) { throw (New-AgentError 'SESSION_NOT_FOUND' "No connection $($Target.connection).") }
    $conn = $conns[[int]$Target.connection]
    if ([bool](Get-SapPropSafe $conn 'DisabledByServer' $false)) { throw (New-AgentError 'SCRIPTING_DISABLED' 'Scripting is disabled by the server. Do not try to work around it.') }
    $sessions = Get-ChildList $conn
    if ($Target.session -ge $sessions.Count) { throw (New-AgentError 'SESSION_NOT_FOUND' "No session $($Target.session).") }
    $ses = $sessions[[int]$Target.session]
    Wait-SapIdle $ses ([datetime]::Now.AddSeconds(5))
    $info = Get-SessionInfo $ses
    $sid = ([string]$info.system).ToUpperInvariant(); $client = [string]$info.client
    if ($sid -ne [string]$Target.sid -or $client -ne [string]$Target.client) {
        throw (New-AgentError 'TARGET_CHANGED' "Session is $sid/$client, command expected $($Target.sid)/$($Target.client).")
    }
    if ($AllowedSystems.Count -gt 0 -and -not ($AllowedSystems -contains "$sid/$client")) {
        throw (New-AgentError 'AGENT_ALLOWLIST' "$sid/$client is not in this agent's -AllowedSystems list.")
    }
    return $ses
}

function Find-Control($Ses, [string]$Id) {
    try { return (Invoke-SapMethod $Ses 'FindById' @($Id)) }
    catch { throw (New-AgentError 'CONTROL_NOT_FOUND' "Control not found: $Id") }
}

function Get-Statusbar($Ses) {
    $sb = $null
    try { $sb = Find-Control $Ses 'wnd[0]/sbar' } catch { return [ordered]@{ text = ''; type = ''; id = ''; number = ''; params = @() } }
    return [ordered]@{
        text   = [string](Get-SapPropSafe $sb 'Text' '')
        type   = [string](Get-SapPropSafe $sb 'MessageType' '')
        id     = ([string](Get-SapPropSafe $sb 'MessageId' '')).Trim()
        number = [string](Get-SapPropSafe $sb 'MessageNumber' '')
        params = @(Get-SapPropSafe $sb 'MessageParameter' '')
        as_popup = [bool](Get-SapPropSafe $sb 'MessageAsPopup' $false)
    }
}

function Get-WindowTexts($Window, [int]$Limit = 60) {
    $texts = New-Object System.Collections.ArrayList
    $queue = New-Object System.Collections.Queue
    $queue.Enqueue($Window)
    $seen = 0
    while ($queue.Count -gt 0 -and $seen -lt 400 -and $texts.Count -lt $Limit) {
        $c = $queue.Dequeue(); $seen++
        $type = [string](Get-SapPropSafe $c 'Type' '')
        if ($type -in @('GuiLabel', 'GuiTextField')) {
            $t = [string](Get-SapPropSafe $c 'Text' '')
            if ($t.Trim()) { [void]$texts.Add($t.Trim()) }
        }
        if ([bool](Get-SapPropSafe $c 'ContainerType' $false)) {
            try { foreach ($ch in (Get-ChildList $c)) { $queue.Enqueue($ch) } } catch { }
        }
    }
    return , $texts.ToArray()
}

function Get-SessionState($Ses) {
    $windows = New-Object System.Collections.ArrayList
    foreach ($w in (Get-ChildList $Ses)) {
        $id = Get-RelId ([string](Get-SapProp $w 'Id'))
        $entry = [ordered]@{ id = $id; type = [string](Get-SapProp $w 'Type'); title = [string](Get-SapPropSafe $w 'Text' ''); texts = @() }
        if ($id -ne 'wnd[0]') { $entry.texts = @(Get-WindowTexts $w) }
        [void]$windows.Add($entry)
    }
    return [ordered]@{ info = (Get-SessionInfo $Ses); busy = [bool](Get-SapProp $Ses 'Busy'); statusbar = (Get-Statusbar $Ses); windows = @($windows.ToArray()) }
}

# ---------------------------------------------------------------- guard
function Test-Guard([string]$Label, $Guard) {
    if ($Label -match $script:HardDenyText) { return [ordered]@{ blocked = $true; reason = "agent hard deny: '$Label'" } }
    foreach ($p in @(Get-Arg $Guard 'deny' @())) {
        if ($Label -match "(?i)$p") { return [ordered]@{ blocked = $true; reason = "'$Label' matches deny /$p/" } }
    }
    foreach ($p in @(Get-Arg $Guard 'save' @())) {
        if ($Label -match "(?i)$p") {
            if (-not [bool](Get-Arg $Guard 'allow_save' $false)) { return [ordered]@{ blocked = $true; reason = "'$Label' is a save action outside an approved run" } }
            return [ordered]@{ guard_class = 'save'; label = $Label }
        }
    }
    return [ordered]@{ label = $Label }
}

function Get-ControlLabel($C) {
    return ("{0} {1}" -f (Get-SapPropSafe $C 'Text' ''), (Get-SapPropSafe $C 'Tooltip' '')).Trim()
}

# ---------------------------------------------------------------- screen tree
$script:TreeProps = @('Id', 'Type', 'Name', 'Text', 'Tooltip', 'Changeable', 'ContainerType')

function Get-NodeTree($C, [int]$Depth, [int]$MaxDepth, [ref]$Count, [int]$MaxNodes) {
    $Count.Value++
    $type = [string](Get-SapPropSafe $C 'Type' '')
    $n = [ordered]@{
        id = Get-RelId ([string](Get-SapPropSafe $C 'Id' '')); type = $type
        name = [string](Get-SapPropSafe $C 'Name' ''); tooltip = [string](Get-SapPropSafe $C 'Tooltip' '')
        changeable = [bool](Get-SapPropSafe $C 'Changeable' $false)
        text = if ($type -eq 'GuiPasswordField') { '***' } else { [string](Get-SapPropSafe $C 'Text' '') }
    }
    switch ($type) {
        'GuiShell' { $n.subtype = [string](Get-SapPropSafe $C 'SubType' '') }
        'GuiCheckBox' { $n.selected = [bool](Get-SapPropSafe $C 'Selected' $false) }
        'GuiRadioButton' { $n.selected = [bool](Get-SapPropSafe $C 'Selected' $false) }
        'GuiTab' { $n.selected = [bool](Get-SapPropSafe $C 'Selected' $false) }
        'GuiComboBox' { $n.key = [string](Get-SapPropSafe $C 'Key' '') }
    }
    if ($type -in @('GuiTextField', 'GuiCTextField', 'GuiComboBox', 'GuiCheckBox')) {
        $lbl = Get-SapPropSafe $C 'LeftLabel'
        if ($null -ne $lbl) { $n.left_label = [string](Get-SapPropSafe $lbl 'Text' '') }
        if ($type -ne 'GuiCheckBox') { $n.required = [bool](Get-SapPropSafe $C 'Required' $false) }
    }
    $children = New-Object System.Collections.ArrayList
    if ($Depth -lt $MaxDepth -and $Count.Value -lt $MaxNodes -and [bool](Get-SapPropSafe $C 'ContainerType' $false)) {
        foreach ($ch in (Get-ChildList $C)) {
            if ($Count.Value -ge $MaxNodes) { break }
            [void]$children.Add((Get-NodeTree $ch ($Depth + 1) $MaxDepth $Count $MaxNodes))
        }
    }
    $n.children = @($children.ToArray())
    return $n
}

function Get-ScreenTree($Ses, $A) {
    $rootId = [string](Get-Arg $A 'root' 'wnd[0]')
    $root = Find-Control $Ses $rootId
    $strategy = [string](Get-Arg $A 'strategy' 'auto')
    if ($strategy -in @('auto', 'object_tree')) {
        try {
            $fullId = [string](Get-SapProp $root 'Id')
            $json = Invoke-SapMethod $Ses 'GetObjectTree' @($fullId, [object[]]$script:TreeProps)
            if ($json) { return [ordered]@{ source = 'GetObjectTree'; tree_json = [string]$json; truncated = $false } }
        } catch {
            if ($strategy -eq 'object_tree') { throw (New-AgentError 'OBJECT_TREE_UNAVAILABLE' 'GetObjectTree is not available in this SAP GUI version.') }
        }
    }
    $count = 0
    $max = [Math]::Min([int](Get-Arg $A 'max_nodes' $MaxTreeNodes), $MaxTreeNodes)
    $tree = Get-NodeTree $root 0 ([int](Get-Arg $A 'max_depth' 30)) ([ref]$count) $max
    return [ordered]@{ source = 'enumeration'; nodes = @($tree); truncated = ($count -ge $max) }
}

# ---------------------------------------------------------------- operations
function Assert-Type($C, [string[]]$Types, [string]$Id) {
    $t = [string](Get-SapProp $C 'Type')
    if ($Types -notcontains $t) { throw (New-AgentError 'WRONG_TYPE' "$Id is $t, expected $($Types -join '/')") }
    return $t
}

function Assert-Shell($C, [string]$SubType, [string]$Id) {
    if ([string](Get-SapPropSafe $C 'SubType' '') -ne $SubType) { throw (New-AgentError 'WRONG_TYPE' "$Id is not a $SubType control") }
}

function Invoke-Operation([string]$Op, $A, $Guard, $Ses, [datetime]$Deadline) {
    switch ($Op) {
        'agent.ping' { return [ordered]@{ agent_version = $script:AgentVersion; time = (Get-UtcStamp); host = $env:COMPUTERNAME } }
        'ledger.status' {
            $e = $script:Ledger[[string](Get-Arg $A 'command_id')]
            if ($null -eq $e) { return [ordered]@{ state = 'never_seen' } }
            $r = if ($e.PSObject.Properties['result']) { $e.result } else { $null }
            return [ordered]@{ state = $e.state; result = $r }
        }
        'sessions.list' {
            $conns = New-Object System.Collections.ArrayList
            $ci = 0
            foreach ($conn in (Get-ChildList (Get-SapEngine))) {
                $disabled = [bool](Get-SapPropSafe $conn 'DisabledByServer' $false)
                $sess = New-Object System.Collections.ArrayList
                if (-not $disabled) {
                    $si = 0
                    foreach ($s in (Get-ChildList $conn)) {
                        $busy = [bool](Get-SapProp $s 'Busy')
                        $entry = [ordered]@{ index = $si; busy = $busy }
                        if (-not $busy) {
                            $info = Get-SessionInfo $s
                            foreach ($k in $info.Keys) { $entry[$k] = $info[$k] }
                            $entry.title = [string](Get-SapPropSafe (Find-Control $s 'wnd[0]') 'Text' '')
                        }
                        [void]$sess.Add($entry); $si++
                    }
                }
                [void]$conns.Add([ordered]@{ index = $ci; description = [string](Get-SapPropSafe $conn 'Description' ''); disabled_by_server = $disabled; sessions = @($sess.ToArray()) })
                $ci++
            }
            return [ordered]@{ connections = @($conns.ToArray()) }
        }
        'session.state' { return [ordered]@{} }
        'batch' {
            $items = @(Get-Arg $A 'steps' @())
            $steps = New-Object System.Collections.ArrayList
            for ($i = 0; $i -lt $items.Count; $i++) {
                $sop = [string]$items[$i].op
                if ($script:BatchOps -notcontains $sop) { throw (New-AgentError 'BATCH_OP_NOT_ALLOWED' "step ${i}: $sop is not allowed in a batch") }
                $g = $Guard
                if ($i -lt $items.Count - 1) {   # a save may only be the last step
                    $g = [pscustomobject]@{ deny = @(Get-Arg $Guard 'deny' @()); save = @(Get-Arg $Guard 'save' @()); allow_save = $false }
                }
                try { $d = Invoke-Operation $sop $items[$i].args $g $Ses $Deadline }
                catch {
                    $err = Get-ErrorInfo $_; $err.message = "step ${i}: $($err.message)"
                    [void]$steps.Add([ordered]@{ op = $sop; status = 'error'; error = $err })
                    return [ordered]@{ steps = @($steps.ToArray()); failed = $true; error = $err }
                }
                if ($d -is [System.Collections.IDictionary] -and $d.Contains('blocked')) {
                    [void]$steps.Add([ordered]@{ op = $sop; status = 'blocked'; data = $d })
                    return [ordered]@{ steps = @($steps.ToArray()); blocked = $true; reason = "step ${i}: $($d.reason)" }
                }
                [void]$steps.Add([ordered]@{ op = $sop; status = 'ok'; data = $d })
            }
            return [ordered]@{ steps = @($steps.ToArray()) }
        }
        'screen.tree' { return (Get-ScreenTree $Ses $A) }
        'screen.hardcopy' {
            # Read-only: SAP GUI's own window capture, saved into the shared folder.
            $name = [string](Get-Arg $A 'name' 'capture')
            if ($name -notmatch '^[A-Za-z0-9_.-]{1,80}$') { throw (New-AgentError 'BAD_NAME' 'Screenshot name may contain letters, digits, _ . - only') }
            $wnd = Find-Control $Ses ([string](Get-Arg $A 'window' 'wnd[0]'))
            # HardCopy signatures differ between SAP GUI releases; try them in turn.
            # Plain [string]/[int] values only: Join-Path returns a wrapped PSObject,
            # which COM receives as an object and rejects with DISP_E_TYPEMISMATCH.
            $png = [string]([System.IO.Path]::Combine([string]$env:TEMP, "sapbridge-$name.png"))
            $bmp = [string]([System.IO.Path]::Combine([string]$env:TEMP, "sapbridge-$name.bmp"))
            $tries = @(, [object[]]@($png, [int]2)) + @(, [object[]]@($png, [int16]2)) + @(, [object[]]@($bmp, [int]0)) + @(, [object[]]@($bmp))
            $saved = $null; $errs = @()
            foreach ($t in $tries) {
                try {
                    $r = Invoke-SapMethod $wnd 'HardCopy' $t
                    $saved = if ($r) { [string]$r } else { [string]$t[0] }
                    if ([System.IO.File]::Exists($saved)) { break }
                    $saved = $null
                } catch { $errs += ("{0} args: {1}" -f ($t.Count), $_.Exception.Message) }
            }
            if (-not $saved) { throw (New-AgentError 'HARDCOPY_FAILED' ($errs -join ' | ')) }
            $dir = Join-Path $BridgeRoot 'screenshots'
            [void][System.IO.Directory]::CreateDirectory($dir)
            $dest = Join-Path $dir ($name + [System.IO.Path]::GetExtension($saved))
            [System.IO.File]::Copy($saved, $dest, $true)
            try { [System.IO.File]::Delete($saved) } catch { }
            return [ordered]@{ file = [System.IO.Path]::GetFileName($dest); bytes = (New-Object System.IO.FileInfo $dest).Length }
        }
        'control.read' {
            $id = [string](Get-Arg $A 'id'); $c = Find-Control $Ses $id
            $type = [string](Get-SapProp $c 'Type')
            $out = [ordered]@{ id = $id; type = $type; tooltip = [string](Get-SapPropSafe $c 'Tooltip' ''); changeable = [bool](Get-SapPropSafe $c 'Changeable' $false) }
            $out.text = if ($type -eq 'GuiPasswordField') { '***' } else { [string](Get-SapPropSafe $c 'Text' '') }
            if ($type -in @('GuiCheckBox', 'GuiRadioButton', 'GuiTab')) { $out.selected = [bool](Get-SapPropSafe $c 'Selected' $false) }
            if ($type -eq 'GuiShell') { $out.subtype = [string](Get-SapPropSafe $c 'SubType' '') }
            if ($type -eq 'GuiComboBox') {
                $out.key = [string](Get-SapPropSafe $c 'Key' '')
                $entries = New-Object System.Collections.ArrayList
                $coll = Get-SapPropSafe $c 'Entries'
                if ($null -ne $coll) {
                    $n = [int](Get-SapProp $coll 'Count')
                    for ($i = 0; $i -lt $n; $i++) { $e = Get-IndexedItem $coll ([int]$i); [void]$entries.Add([ordered]@{ key = [string](Get-SapProp $e 'Key'); value = [string](Get-SapProp $e 'Value') }) }
                }
                $out.entries = @($entries.ToArray())
            }
            $lbl = Get-SapPropSafe $c 'LeftLabel'
            if ($null -ne $lbl) { $out.left_label = [string](Get-SapPropSafe $lbl 'Text' '') }
            $out.max_length = Get-SapPropSafe $c 'MaxLength'
            return $out
        }
        'control.set_text' {
            $id = [string](Get-Arg $A 'id')
            if ($id -match 'okcd$') { throw (New-AgentError 'OKCODE_BLOCKED' 'Use session.start_transaction instead of typing into the command field.') }
            $c = Find-Control $Ses $id
            [void](Assert-Type $c $script:TextTypes $id)
            if (-not [bool](Get-SapProp $c 'Changeable')) { throw (New-AgentError 'NOT_CHANGEABLE' "$id is not changeable (display mode or protected field).") }
            $prev = [string](Get-SapProp $c 'Text')
            Set-SapProp $c 'Text' ([string](Get-Arg $A 'value' ''))
            return [ordered]@{ previous = $prev; new = [string](Get-SapProp $c 'Text') }
        }
        'control.set_checkbox' {
            $id = [string](Get-Arg $A 'id'); $c = Find-Control $Ses $id
            [void](Assert-Type $c @('GuiCheckBox') $id)
            if (-not [bool](Get-SapProp $c 'Changeable')) { throw (New-AgentError 'NOT_CHANGEABLE' "$id is not changeable.") }
            $prev = [bool](Get-SapProp $c 'Selected')
            Set-SapProp $c 'Selected' ([bool](Get-Arg $A 'selected' $false))
            return [ordered]@{ previous = $prev; new = [bool](Get-SapProp $c 'Selected') }
        }
        'control.set_combo' {
            $id = [string](Get-Arg $A 'id'); $c = Find-Control $Ses $id
            [void](Assert-Type $c @('GuiComboBox') $id)
            # Some combos (e.g. BP grouping) raise E_NOTIMPL when 'Key' is read; reading is optional,
            # and if setting 'Key' fails too, the entry is chosen through its displayed value.
            $want = [string](Get-Arg $A 'key' '')
            $prev = [string](Get-SapPropSafe $c 'Key' (Get-SapPropSafe $c 'Value' ''))
            try { Set-SapProp $c 'Key' $want }
            catch {
                $entries = Get-SapProp $c 'Entries'; $n = [int](Get-SapProp $entries 'Count'); $hit = $null
                for ($i = 0; $i -lt $n; $i++) { $e = Get-IndexedItem $entries ([int]$i); if ([string](Get-SapProp $e 'Key') -eq $want) { $hit = [string](Get-SapProp $e 'Value'); break } }
                if ($null -eq $hit) { throw (New-AgentError 'COMBO_KEY_NOT_FOUND' "No entry with key '$want' in $id") }
                Set-SapProp $c 'Value' $hit
            }
            $now = [string](Get-SapPropSafe $c 'Key' '')
            if ($now -and $now.Trim() -ne $want) { throw (New-AgentError 'COMBO_NOT_SET' "Combo $id shows '$now', not '$want'") }
            return [ordered]@{ previous = $prev; new = $want }
        }
        'control.focus' {
            # Puts the cursor on a field (e.g. a table line before "Choose"). Changes no data.
            $id = [string](Get-Arg $A 'id'); $c = Find-Control $Ses $id
            [void](Invoke-SapMethod $c 'SetFocus')
            return [ordered]@{ id = $id; focused = $true }
        }
        'control.select' {
            $id = [string](Get-Arg $A 'id'); $c = Find-Control $Ses $id
            [void](Assert-Type $c @('GuiRadioButton', 'GuiTab', 'GuiMenu', 'GuiContextMenu') $id)
            $g = Test-Guard (Get-ControlLabel $c) $Guard
            if ($g.Contains('blocked')) { return $g }
            $prev = Get-SapPropSafe $c 'Selected'
            [void](Invoke-SapMethod $c 'Select')
            Wait-SapIdle $Ses $Deadline
            $g.previous = $prev
            return $g
        }
        'control.press' {
            $id = [string](Get-Arg $A 'id'); $c = Find-Control $Ses $id
            [void](Assert-Type $c @('GuiButton') $id)
            $g = Test-Guard (Get-ControlLabel $c) $Guard
            if ($g.Contains('blocked')) { return $g }
            [void](Invoke-SapMethod $c 'Press')
            Wait-SapIdle $Ses $Deadline
            return $g
        }
        'session.send_vkey' {
            $vkey = [int](Get-Arg $A 'vkey' -1)
            if ($script:AllowedVKeys -notcontains $vkey) { throw (New-AgentError 'VKEY_NOT_ALLOWED' "Virtual key $vkey is not allowed.") }
            if ($vkey -eq 11 -and -not [bool](Get-Arg $Guard 'allow_save' $false)) { return [ordered]@{ blocked = $true; reason = 'save key outside an approved run' } }
            $w = Find-Control $Ses ([string](Get-Arg $A 'window' 'wnd[0]'))
            [void](Invoke-SapMethod $w 'SendVKey' @([int]$vkey))
            Wait-SapIdle $Ses $Deadline
            return [ordered]@{ vkey = $vkey; guard_class = $(if ($vkey -eq 11) { 'save' } else { $null }) }
        }
        'session.start_transaction' {
            $tcode = ([string](Get-Arg $A 'tcode' '')).ToUpperInvariant()
            if ($tcode -notmatch '^(/[A-Z0-9]{1,10}/)?[A-Z0-9_]{2,20}$') { throw (New-AgentError 'INVALID_TCODE' "Invalid transaction code '$tcode'.") }
            if ($script:HardDenyTcodes -contains $tcode) { throw (New-AgentError 'AGENT_HARD_DENY' "$tcode is never opened by the agent.") }
            if ((Get-ChildList $Ses).Count -gt 1) { throw (New-AgentError 'MODAL_OPEN' 'A dialog is open. Read and resolve it first.') }
            $prev = [string](Get-SessionInfo $Ses).transaction
            if ($script:EasyAccess -notcontains $prev.ToUpperInvariant() -and -not [bool](Get-Arg $A 'allow_leave' $false)) {
                throw (New-AgentError 'WOULD_LEAVE_UNSAVED' "Leaving $prev with /n could discard unsaved changes.")
            }
            $ok = Find-Control $Ses 'wnd[0]/tbar[0]/okcd'
            Set-SapProp $ok 'Text' "/n$tcode"
            [void](Invoke-SapMethod (Find-Control $Ses 'wnd[0]') 'SendVKey' @([int]0))
            Wait-SapIdle $Ses $Deadline
            $now = [string](Get-SessionInfo $Ses).transaction
            return [ordered]@{ previous = $prev; new = $now; confirmed = ($now.ToUpperInvariant() -eq $tcode) }
        }
        # ---------------------------------------------------- ALV grid
        { $_ -like 'grid.*' } {
            $id = [string](Get-Arg $A 'id'); $g = Find-Control $Ses $id
            Assert-Shell $g 'GridView' $id
            switch ($Op) {
                'grid.info' {
                    $cols = @(); $order = Get-SapPropSafe $g 'ColumnOrder'
                    if ($null -ne $order) { $n = [int](Get-SapProp $order 'Count'); for ($i = 0; $i -lt $n; $i++) { $cols += [string](Get-IndexedItem $order ([int]$i)) } }
                    $titles = @($cols | ForEach-Object { try { [string](Invoke-SapMethod $g 'GetDisplayedColumnTitle' @($_)) } catch { '' } })
                    $tb = @()
                    $tbn = [int](Get-SapPropSafe $g 'ToolbarButtonCount' 0)
                    for ($i = 0; $i -lt $tbn; $i++) {
                        $tb += [ordered]@{ id = [string](Invoke-SapMethod $g 'GetToolbarButtonId' @([int]$i)); text = [string](Invoke-SapMethod $g 'GetToolbarButtonText' @([int]$i)); tooltip = [string](Invoke-SapMethod $g 'GetToolbarButtonTooltip' @([int]$i)) }
                    }
                    return [ordered]@{ row_count = [int](Get-SapProp $g 'RowCount'); column_count = [int](Get-SapProp $g 'ColumnCount')
                        columns = $cols; column_titles = $titles; visible_row_count = [int](Get-SapPropSafe $g 'VisibleRowCount' 0)
                        current_cell = @([int](Get-SapPropSafe $g 'CurrentCellRow' -1), [string](Get-SapPropSafe $g 'CurrentCellColumn' ''))
                        selected_rows = [string](Get-SapPropSafe $g 'SelectedRows' ''); toolbar = $tb }
                }
                'grid.read' {
                    $total = [int](Get-SapProp $g 'RowCount')
                    $first = [int](Get-Arg $A 'first_row' 0); $count = [Math]::Min([int](Get-Arg $A 'row_count' 50), 200)
                    $cols = @(Get-Arg $A 'columns' @())
                    if ($cols.Count -eq 0) { $order = Get-SapProp $g 'ColumnOrder'; $n = [int](Get-SapProp $order 'Count'); for ($i = 0; $i -lt $n; $i++) { $cols += [string](Get-IndexedItem $order ([int]$i)) } }
                    $visible = [Math]::Max([int](Get-SapPropSafe $g 'VisibleRowCount' 20), 1)
                    $rows = New-Object System.Collections.ArrayList
                    for ($r = $first; $r -lt [Math]::Min($first + $count, $total); $r++) {
                        if ((($r - $first) % $visible) -eq 0) { Set-SapProp $g 'FirstVisibleRow' ([int]$r) }  # ALV loads rows lazily
                        $row = [ordered]@{}
                        foreach ($col in $cols) { $row[$col] = [string](Invoke-SapMethod $g 'GetCellValue' @([int]$r, [string]$col)) }
                        [void]$rows.Add($row)
                    }
                    return [ordered]@{ rows = @($rows.ToArray()); first_row = $first; total_rows = $total }
                }
                'grid.set_current_cell' { [void](Invoke-SapMethod $g 'SetCurrentCell' @([int](Get-Arg $A 'row'), [string](Get-Arg $A 'column'))); return [ordered]@{ current_cell = @((Get-Arg $A 'row'), (Get-Arg $A 'column')) } }
                'grid.select_rows' { $sel = (@(Get-Arg $A 'rows' @()) -join ','); Set-SapProp $g 'SelectedRows' $sel; return [ordered]@{ selected_rows = $sel } }
                'grid.double_click' { [void](Invoke-SapMethod $g 'DoubleClick' @([int](Get-Arg $A 'row'), [string](Get-Arg $A 'column'))); Wait-SapIdle $Ses $Deadline; return [ordered]@{ row = (Get-Arg $A 'row'); column = (Get-Arg $A 'column') } }
                'grid.press_toolbar' {
                    $btn = [string](Get-Arg $A 'button'); $label = $btn
                    $tbn = [int](Get-SapPropSafe $g 'ToolbarButtonCount' 0)
                    for ($i = 0; $i -lt $tbn; $i++) {
                        if ([string](Invoke-SapMethod $g 'GetToolbarButtonId' @([int]$i)) -eq $btn) {
                            $label = "{0} {1} {2}" -f $btn, (Invoke-SapMethod $g 'GetToolbarButtonText' @([int]$i)), (Invoke-SapMethod $g 'GetToolbarButtonTooltip' @([int]$i))
                        }
                    }
                    $gd = Test-Guard ($label -replace '&', '') $Guard
                    if ($gd.Contains('blocked')) { return $gd }
                    [void](Invoke-SapMethod $g 'PressToolbarButton' @($btn)); Wait-SapIdle $Ses $Deadline
                    return $gd
                }
                'grid.modify_cell' {
                    $row = [int](Get-Arg $A 'row'); $col = [string](Get-Arg $A 'column')
                    $prev = [string](Invoke-SapMethod $g 'GetCellValue' @($row, $col))
                    [void](Invoke-SapMethod $g 'ModifyCell' @($row, $col, [string](Get-Arg $A 'value' '')))
                    return [ordered]@{ previous = $prev; new = [string](Invoke-SapMethod $g 'GetCellValue' @($row, $col)) }
                }
                default { throw (New-AgentError 'UNKNOWN_OP' $Op) }
            }
        }
        # ---------------------------------------------------- toolbar control (e.g. CJ20N "Create")
        { $_ -like 'toolbar.*' } {
            $id = [string](Get-Arg $A 'id'); $t = Find-Control $Ses $id
            Assert-Shell $t 'Toolbar' $id
            $n = [int](Get-SapPropSafe $t 'ButtonCount' 0)
            $buttons = @()
            for ($i = 0; $i -lt $n; $i++) {
                $buttons += [ordered]@{ id = [string](Invoke-SapMethod $t 'GetButtonId' @([int]$i)); text = [string](Invoke-SapMethod $t 'GetButtonText' @([int]$i))
                    tooltip = [string](Invoke-SapMethod $t 'GetButtonTooltip' @([int]$i)); type = [string](Invoke-SapMethod $t 'GetButtonType' @([int]$i))
                    enabled = [bool](Invoke-SapMethod $t 'GetButtonEnabled' @([int]$i)) }
            }
            if ($Op -eq 'toolbar.info') { return [ordered]@{ buttons = $buttons } }
            $btn = [string](Get-Arg $A 'button')
            $hit = @($buttons | Where-Object { $_.id -eq $btn })
            if ($hit.Count -ne 1) { throw (New-AgentError 'BUTTON_NOT_FOUND' "No button '$btn' in $id") }
            $label = ("{0} {1} {2}" -f $btn, $hit[0].text, $hit[0].tooltip) -replace '&', ''
            $gd = Test-Guard $label $Guard
            if ($gd.Contains('blocked')) { return $gd }
            switch ($Op) {
                'toolbar.press' { [void](Invoke-SapMethod $t 'PressButton' @($btn)); Wait-SapIdle $Ses $Deadline; return $gd }
                'toolbar.press_context' {
                    $item = [string](Get-Arg $A 'item_text')
                    $gi = Test-Guard $item $Guard
                    if ($gi.Contains('blocked')) { return $gi }
                    [void](Invoke-SapMethod $t 'PressContextButton' @($btn))
                    [void](Invoke-SapMethod $t 'SelectContextMenuItemByText' @($item)); Wait-SapIdle $Ses $Deadline
                    return [ordered]@{ label = $label; item = $item }
                }
                default { throw (New-AgentError 'UNKNOWN_OP' $Op) }
            }
        }
        # ---------------------------------------------------- tree (SPRO, Easy Access)
        { $_ -like 'tree.*' } {
            $id = [string](Get-Arg $A 'id'); $t = Find-Control $Ses $id
            Assert-Shell $t 'Tree' $id
            $key = [string](Get-Arg $A 'node_key' '')
            switch ($Op) {
                'tree.info' {
                    $keys = Invoke-SapMethod $t 'GetAllNodeKeys'
                    $n = [int](Get-SapProp $keys 'Count'); $max = [Math]::Min([int](Get-Arg $A 'max_nodes' 500), 2000)
                    $nodes = New-Object System.Collections.ArrayList
                    for ($i = 0; $i -lt [Math]::Min($n, $max); $i++) {
                        $k = [string](Get-IndexedItem $keys ([int]$i))
                        $folder = $false; $expanded = $false
                        try { $folder = [bool](Invoke-SapMethod $t 'IsFolder' @($k)) } catch { }
                        try { $expanded = [bool](Invoke-SapMethod $t 'IsFolderExpanded' @($k)) } catch { }
                        $parent = ''
                        try { $parent = [string](Invoke-SapMethod $t 'GetParent' @($k)) } catch { }
                        [void]$nodes.Add([ordered]@{ key = $k; text = [string](Invoke-SapMethod $t 'GetNodeTextByKey' @($k)); parent = $parent; folder = $folder; expanded = $expanded })
                    }
                    $treeType = ''
                    try { $treeType = [string](Invoke-SapMethod $t 'GetTreeType') } catch { }
                    return [ordered]@{ tree_type = $treeType; total_nodes = $n; nodes = @($nodes.ToArray()) }
                }
                'tree.expand' { [void](Invoke-SapMethod $t 'ExpandNode' @($key)); Wait-SapIdle $Ses $Deadline; return [ordered]@{ expanded = $key } }
                'tree.select' { [void](Invoke-SapMethod $t 'SelectNode' @($key)); return [ordered]@{ selected = $key } }
                'tree.double_click' {
                    $gd = Test-Guard ([string](Invoke-SapMethod $t 'GetNodeTextByKey' @($key))) $Guard
                    if ($gd.Contains('blocked')) { return $gd }
                    # Column trees (type 2, e.g. the dialog structure of view clusters such as OKO6) react
                    # only to DoubleClickItem on a column; simple trees to DoubleClickNode.
                    $ttype = ''; try { $ttype = [string](Invoke-SapMethod $t 'GetTreeType') } catch { }
                    $done = $false
                    if ($ttype -eq '2') {
                        try {
                            $col = [string](Get-IndexedItem (Invoke-SapMethod $t 'GetColumnNames') 0)
                            [void](Invoke-SapMethod $t 'SelectItem' @($key, $col))
                            [void](Invoke-SapMethod $t 'DoubleClickItem' @($key, $col)); $done = $true
                        } catch { $done = $false }
                    }
                    if (-not $done) { [void](Invoke-SapMethod $t 'DoubleClickNode' @($key)) }
                    Wait-SapIdle $Ses $Deadline
                    return $gd
                }
                default { throw (New-AgentError 'UNKNOWN_OP' $Op) }
            }
        }
        # ---------------------------------------------------- table control (SM30 views)
        { $_ -like 'table.*' } {
            $id = [string](Get-Arg $A 'id'); $tbl = Find-Control $Ses $id
            [void](Assert-Type $tbl @('GuiTableControl') $id)
            switch ($Op) {
                'table.read' {
                    $cols = Get-SapProp $tbl 'Columns'; $nc = [int](Get-SapProp $cols 'Count')
                    $colInfo = @(); for ($c = 0; $c -lt $nc; $c++) { $col = Get-IndexedItem $cols ([int]$c); $colInfo += [ordered]@{ index = $c; title = [string](Get-SapPropSafe $col 'Title' '') } }
                    $vis = [int](Get-SapProp $tbl 'VisibleRowCount')
                    $rows = New-Object System.Collections.ArrayList
                    for ($r = 0; $r -lt $vis; $r++) {
                        $vals = @()
                        for ($c = 0; $c -lt $nc; $c++) {
                            try { $cell = Invoke-SapMethod $tbl 'GetCell' @([int]$r, [int]$c)
                                if ($r -eq 0) { $colInfo[$c].name = (Get-RelId ([string](Get-SapProp $cell 'Id'))) -replace '^.*/[a-z]+', '' -replace '\[\d+,\d+\]$', '' }
                                $vals += $(if ([string](Get-SapProp $cell 'Type') -eq 'GuiPasswordField') { '***' } else { [string](Get-SapPropSafe $cell 'Text' '') })
                            } catch { $vals += $null }
                        }
                        [void]$rows.Add($vals)
                    }
                    return [ordered]@{ columns = $colInfo; row_count = [int](Get-SapProp $tbl 'RowCount'); visible_row_count = $vis
                        scroll_position = [int](Get-SapProp (Get-SapProp $tbl 'VerticalScrollbar') 'Position'); rows = @($rows.ToArray()) }
                }
                'table.scroll' {
                    $sb = Get-SapProp $tbl 'VerticalScrollbar'; $prev = [int](Get-SapProp $sb 'Position')
                    Set-SapProp $sb 'Position' ([int](Get-Arg $A 'position' 0)); Wait-SapIdle $Ses $Deadline
                    $tbl = Find-Control $Ses $id   # the table object is re-created after scrolling
                    return [ordered]@{ previous = $prev; new = [int](Get-SapProp (Get-SapProp $tbl 'VerticalScrollbar') 'Position') }
                }
                'table.set_cell' {
                    $cell = Invoke-SapMethod $tbl 'GetCell' @([int](Get-Arg $A 'row'), [int](Get-Arg $A 'column'))
                    [void](Assert-Type $cell $script:TextTypes 'cell')
                    if (-not [bool](Get-SapProp $cell 'Changeable')) { throw (New-AgentError 'NOT_CHANGEABLE' 'Cell is not changeable.') }
                    $prev = [string](Get-SapProp $cell 'Text'); Set-SapProp $cell 'Text' ([string](Get-Arg $A 'value' ''))
                    return [ordered]@{ cell_id = (Get-RelId ([string](Get-SapProp $cell 'Id'))); previous = $prev; new = [string](Get-SapProp $cell 'Text') }
                }
                'table.select_row' {
                    $rowObj = Invoke-SapMethod $tbl 'GetAbsoluteRow' @([int](Get-Arg $A 'row'))
                    Set-SapProp $rowObj 'Selected' ([bool](Get-Arg $A 'selected' $true))
                    return [ordered]@{ row = (Get-Arg $A 'row'); selected = [bool](Get-SapProp $rowObj 'Selected') }
                }
                default { throw (New-AgentError 'UNKNOWN_OP' $Op) }
            }
        }
        default { throw (New-AgentError 'UNKNOWN_OP' "Unknown operation '$Op'.") }
    }
}

# ---------------------------------------------------------------- command handling
function Invoke-BridgeCommand($Cmd) {
    $cid = [string]$Cmd.command_id; $op = [string]$Cmd.op
    $started = Get-UtcStamp
    $prior = $script:Ledger[$cid]
    if ($null -ne $prior) {
        if ($prior.state -eq 'done') { $r = $prior.result; $r | Add-Member -NotePropertyName duplicate -NotePropertyValue $true -Force; return $r }
        return [ordered]@{ command_id = $cid; status = 'rejected'; error = [ordered]@{ code = 'DUPLICATE_INTERRUPTED'; message = 'Command started earlier and never finished; it is not executed again.' } }
    }
    if ([DateTimeOffset]::Parse([string]$Cmd.expires_at) -lt [DateTimeOffset]::UtcNow) {
        return [ordered]@{ command_id = $cid; status = 'rejected'; error = [ordered]@{ code = 'EXPIRED'; message = 'Command expired before it was picked up.' } }
    }
    if ($op -ne 'ledger.status') { Add-LedgerEntry ([ordered]@{ command_id = $cid; state = 'started'; op = $op; time = $started }) }
    $timeoutMs = [Math]::Max([int](Get-Arg $Cmd 'timeout_ms' 30000), 1000)
    $deadline = (Get-Date).AddMilliseconds($timeoutMs)
    $result = [ordered]@{ protocol = 1; command_id = $cid; agent_version = $script:AgentVersion }
    $ses = $null
    try {
        $target = Get-Arg $Cmd 'target'
        if ($null -ne $target) { $ses = Resolve-Session $target $deadline }
        $data = Invoke-Operation $op (Get-Arg $Cmd 'args') (Get-Arg $Cmd 'guard') $ses $deadline
        $result.status = if ($data -is [System.Collections.IDictionary] -and $data.Contains('blocked')) { 'blocked' } else { 'ok' }
        $result.data = $data
        if ($data -is [System.Collections.IDictionary] -and $data.Contains('failed')) { $result.status = 'error'; $result.error = $data.error }
    } catch {
        $result.status = 'error'
        $result.error = Get-ErrorInfo $_
    }
    $result.started_at = $started
    $result.finished_at = Get-UtcStamp
    if ($null -ne $ses) { try { $result.state = Get-SessionState $ses } catch { $result.state_error = (Get-ErrorInfo $_) } }
    if ($op -ne 'ledger.status') { Add-LedgerEntry ([ordered]@{ command_id = $cid; state = 'done'; result = $result; time = (Get-UtcStamp) }) }
    return $result
}

function Write-Result($Result, [byte[]]$Key) {
    $path = Join-Path (Join-Path $BridgeRoot 'outbox') ("{0}.result.json" -f $Result.command_id)
    Write-ShareFile $path (ConvertTo-Envelope $Result $Key)
}

function Write-Heartbeat([byte[]]$Key, [string]$Busy) {
    $hb = [ordered]@{ time = (Get-UtcStamp); agent_version = $script:AgentVersion; host = $env:COMPUTERNAME; user = $env:USERNAME
        pid = $PID; ps_version = $PSVersionTable.PSVersion.ToString(); apartment = [Threading.Thread]::CurrentThread.ApartmentState.ToString(); busy_command = $Busy }
    $stamp = (Get-Date).ToUniversalTime().ToString('yyyyMMddTHHmmssfff')
    Write-ShareFile (Join-Path (Join-Path $BridgeRoot 'outbox') "agent.heartbeat.$stamp.json") (ConvertTo-Envelope $hb $Key)
}

function Invoke-InboxFile([string]$Path, [byte[]]$Key, [string]$ProcessingDir, [string]$Text = $null) {
    $name = [System.IO.Path]::GetFileName($Path)
    $isMailbox = ($name -eq 'next.cmd.json')
    if (-not $isMailbox -and $script:SeenFiles.ContainsKey($name)) { return }
    if ($null -ne $Text) { $text = $Text }
    else { try { $text = [System.IO.File]::ReadAllText($Path) } catch { return } }   # withdrawn or still being written
    try { $cmd = ConvertFrom-Envelope $text $Key }
    catch {
        if ($isMailbox) { return }   # empty marker or partly written: the next poll reads it again
        if ($text.Trim().EndsWith('}')) {   # complete but unverifiable: reject it once
            $script:SeenFiles[$name] = $true
            $stem = $name -replace '\.cmd\.json$', ''
            Write-Result ([ordered]@{ protocol = 1; command_id = $stem; status = 'rejected'; error = (Get-ErrorInfo $_) }) $Key
        }
        return
    }
    if (-not $isMailbox) { $script:SeenFiles[$name] = $true }
    $cid = [string]$cmd.command_id
    if ($script:Seen.ContainsKey($cid)) { return }   # already handled; the MCP server removes it
    $script:Seen[$cid] = $true
    # Claim by creating outbox/<id>.claim, then make sure the MCP server has not withdrawn
    # the command in the meantime. Nothing is ever deleted on the share.
    Write-ShareFile (Join-Path (Join-Path $BridgeRoot 'outbox') "$cid.claim") (Get-UtcStamp)
    $still = $false
    try { $still = if ($isMailbox) { [System.IO.File]::ReadAllText($Path) -eq $text } else { [System.IO.File]::Exists($Path) } } catch { }
    if (-not $still) { Write-AgentLog "withdrawn $cid"; return }
    $claimed = Join-Path $ProcessingDir "$cid.cmd.json"
    [System.IO.File]::WriteAllText($claimed, $text, (New-Object System.Text.UTF8Encoding $false))
    try {
        Write-AgentLog "run $cid $($cmd.op)"
        $result = Invoke-BridgeCommand $cmd
    } catch {
        $result = [ordered]@{ protocol = 1; command_id = $cid; status = 'rejected'; error = (Get-ErrorInfo $_) }
    }
    try { Write-Result $result $Key } catch { Write-AgentLog "cannot write result $cid : $($_.Exception.Message)" }
    Write-AgentLog "done $cid $($result.status)"
    try { [System.IO.File]::Delete($claimed) } catch { }
}

function Update-NextSeq([string]$Name) {
    if ($Name -match '^c(\d{8})\.cmd\.json$') { $n = [int]$Matches[1] + 1; if ($n -gt $script:NextSeq) { $script:NextSeq = $n } }
}

function Start-Agent {
    if ([Threading.Thread]::CurrentThread.ApartmentState -ne 'STA') { Write-Warning 'Run with powershell.exe -STA for SAP GUI COM access.' }
    foreach ($d in @($StateDir, (Join-Path $StateDir 'processing'))) { [void][System.IO.Directory]::CreateDirectory($d) }
    if (-not [System.IO.Directory]::Exists((Join-Path $BridgeRoot 'inbox'))) { throw "Bridge folder $BridgeRoot\inbox not found. Check the RDP folder redirection." }
    [void][System.IO.Directory]::CreateDirectory((Join-Path $BridgeRoot 'outbox'))
    $key = Read-BridgeKey $KeyPath
    Initialize-Ledger
    $script:Seen = @{}
    $script:SeenFiles = @{}
    foreach ($k in $script:Ledger.Keys) { $script:Seen[$k] = $true }
    try { $script:NextSeq = [int]([System.IO.File]::ReadAllText((Join-Path $BridgeRoot '.mac-seq')).Trim()) + 1 } catch { $script:NextSeq = 1 }
    $processing = Join-Path $StateDir 'processing'
    foreach ($left in [System.IO.Directory]::GetFiles($processing, '*.cmd.json')) {
        Write-AgentLog "found interrupted command $([System.IO.Path]::GetFileName($left)); it will not be re-run"
        [System.IO.File]::Delete($left)
    }
    Write-AgentLog "SapBridgeAgent $script:AgentVersion watching $BridgeRoot (allowlist: $($AllowedSystems -join ', '))"
    $lastHb = [datetime]::MinValue
    $lastList = [datetime]::MinValue
    $inbox = Join-Path $BridgeRoot 'inbox'
    $mailbox = Join-Path $inbox 'next.cmd.json'
    $script:LastMailbox = $null
    while ($true) {
        if (((Get-Date) - $lastHb).TotalSeconds -ge $HeartbeatSeconds) {
            try { Write-Heartbeat $key '' } catch { Write-AgentLog "heartbeat failed: $($_.Exception.Message)" }
            $lastHb = Get-Date
        }
        # Fastest path: inbox/next.cmd.json always exists and the MCP server overwrites
        # it per command; changed content of a known file shows up sooner over
        # RDP than a new file name.
        $mbText = $null
        try { $mbText = [System.IO.File]::ReadAllText($mailbox) } catch { }
        if ($null -ne $mbText -and $mbText -ne $script:LastMailbox) {
            $script:LastMailbox = $mbText
            Invoke-InboxFile $mailbox $key $processing $mbText
            continue
        }
        # Next fast path: the MCP server numbers commands, so check for the next name
        # (~0.5 s over RDP) instead of listing the folder (3-6 s).
        $next = Join-Path $inbox ('c{0:D8}.cmd.json' -f $script:NextSeq)
        $found = $false
        try { $found = [System.IO.File]::Exists($next) } catch { }
        if ($found) {
            Invoke-InboxFile $next $key $processing
            Update-NextSeq ([System.IO.Path]::GetFileName($next))
            continue
        }
        # Safety net: a full listing every 15 s catches skipped numbers and resyncs.
        if (((Get-Date) - $lastList).TotalSeconds -ge 15) {
            try {
                foreach ($f in @([System.IO.Directory]::GetFiles($inbox, '*.cmd.json') | Where-Object { [System.IO.Path]::GetFileName($_) -ne 'next.cmd.json' } | Sort-Object)) {
                    Invoke-InboxFile $f $key $processing
                    Update-NextSeq ([System.IO.Path]::GetFileName($f))
                }
            } catch { Write-AgentLog "cannot list inbox: $($_.Exception.Message)" }
            $lastList = Get-Date
        }
        if ($Once) { break }
        Start-Sleep -Milliseconds $PollMs
    }
}

# Dot-sourcing (tests) loads the functions without starting the loop.
if ($MyInvocation.InvocationName -ne '.') { Start-Agent }
