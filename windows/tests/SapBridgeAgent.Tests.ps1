# Pester 5 tests for SapBridgeAgent.ps1 using fake SAP GUI objects.
#   Invoke-Pester -Path .\windows\tests
BeforeAll {
    $script:AgentPath = Join-Path $PSScriptRoot '..\SapBridgeAgent.ps1'
    . $script:AgentPath -BridgeRoot $TestDrive -StateDir (Join-Path $TestDrive 'state')

    function New-FakeCollection([object[]]$Items) {
        $c = [pscustomobject]@{ Items = $Items; Count = $Items.Count }
        $c | Add-Member ScriptMethod ElementAt { param([int]$i) $this.Items[$i] }
        return $c
    }
    function New-Fake([string]$Id, [string]$Type, [hashtable]$Props = @{}, [object[]]$Children = @()) {
        $o = [pscustomobject]@{ Id = "/app/con[0]/ses[0]/$Id"; Type = $Type; Name = ($Id -split '/')[-1]; Text = ''; Tooltip = ''
            Changeable = $false; ContainerType = ($Children.Count -gt 0); Children = (New-FakeCollection $Children); Pressed = 0 }
        foreach ($k in $Props.Keys) { $o | Add-Member NoteProperty $k $Props[$k] -Force }
        $o | Add-Member ScriptMethod Press { $this.Pressed++ }
        $o | Add-Member ScriptMethod SendVKey { param([int]$k) $script:LastVKey = $k }
        return $o
    }
    function New-FakeSession([string]$Sid = 'S4D', [string]$Client = '100') {
        $okcd = New-Fake 'wnd[0]/tbar[0]/okcd' 'GuiOkCodeField' @{ Changeable = $true }
        $field = New-Fake 'wnd[0]/usr/ctxtV_T052-ZTERM' 'GuiCTextField' @{ Changeable = $true; Text = 'OLD' }
        $del = New-Fake 'wnd[0]/tbar[1]/btn[14]' 'GuiButton' @{ Tooltip = 'Delete (Shift+F2)' }
        $rel = New-Fake 'wnd[0]/tbar[1]/btn[7]' 'GuiButton' @{ Text = 'Release' }
        $save = New-Fake 'wnd[0]/tbar[0]/btn[11]' 'GuiButton' @{ Tooltip = 'Save (Ctrl+S)' }
        $sbar = New-Fake 'wnd[0]/sbar' 'GuiStatusbar' @{ Text = 'Data was saved'; MessageType = 'S'; MessageId = 'SV'; MessageNumber = '018' }
        $usr = New-Fake 'wnd[0]/usr' 'GuiUserArea' @{} @($field)
        $wnd = New-Fake 'wnd[0]' 'GuiMainWindow' @{ Text = 'SAP Easy Access' } @($okcd, $usr, $del, $rel, $save, $sbar)
        $all = @{}; foreach ($c in @($okcd, $field, $del, $rel, $save, $sbar, $usr, $wnd)) { $all[(Get-RelId $c.Id)] = $c }
        $ses = [pscustomobject]@{ Busy = $false; Children = (New-FakeCollection @($wnd)); All = $all
            Info = [pscustomobject]@{ SystemName = $Sid; Client = $Client; User = 'U'; Language = 'EN'; Transaction = 'SESSION_MANAGER'; Program = 'P'; ScreenNumber = 100 } }
        $ses | Add-Member ScriptMethod FindById { param([string]$id) $c = $this.All[$id]; if ($null -eq $c) { throw "not found $id" }; $c }
        return $ses
    }
    $script:Ses = New-FakeSession
    $conn = [pscustomobject]@{ DisabledByServer = $false; Description = 'S4D'; Children = (New-FakeCollection @($script:Ses)) }
    $script:FakeEngine = [pscustomobject]@{ Children = (New-FakeCollection @($conn)) }
    $script:EngineFactory = { $script:FakeEngine }
    New-Item -ItemType Directory -Path (Join-Path $TestDrive 'state') -Force | Out-Null
    Initialize-Ledger
    $script:Target = [pscustomobject]@{ connection = 0; session = 0; sid = 'S4D'; client = '100' }
    function New-Cmd([string]$Op, $A = @{}, $Guard = @{ deny = @('delet'); save = @('\bsave\b'); allow_save = $false }, $Target = $script:Target) {
        [pscustomobject]@{ command_id = [guid]::NewGuid().ToString('N'); op = $Op; args = [pscustomobject]$A; guard = [pscustomobject]$Guard
            target = $Target; timeout_ms = 5000; expires_at = [DateTimeOffset]::UtcNow.AddMinutes(1).ToString('o') }
    }
}

Describe 'Envelope compatibility with the Python server' {
    It 'verifies a vector sealed by sapagent.signing' {
        $key = Read-BridgeKey (New-Item (Join-Path $TestDrive 'k') -Value '000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f' -Force).FullName
        $env = '{"v": 1, "payload": "eyJhcmdzIjoge30sICJjb21tYW5kX2lkIjogInZlY3Rvci0xIiwgIm5vdGUiOiAiWmFobHVuZ3NiZWRpbmd1bmcgw7wiLCAib3AiOiAiYWdlbnQucGluZyJ9", "hmac": "4ad6edbb70b01048d8627d7c781a7a217b2c10db2e94f06352fe7240352ec863"}'
        $cmd = ConvertFrom-Envelope $env $key
        $cmd.command_id | Should -Be 'vector-1'
        $cmd.note | Should -Be 'Zahlungsbedingung ü'
        { ConvertFrom-Envelope ($env -replace '4ad6', '4ad7') $key } | Should -Throw
    }
}

Describe 'Operations' {
    It 'lists sessions with identity' {
        $r = Invoke-BridgeCommand (New-Cmd 'sessions.list' -Target $null)
        $r.status | Should -Be 'ok'
        $r.data.connections[0].sessions[0].system | Should -Be 'S4D'
    }
    It 'returns the previous value on set_text' {
        $r = Invoke-BridgeCommand (New-Cmd 'control.set_text' @{ id = 'wnd[0]/usr/ctxtV_T052-ZTERM'; value = 'Z030' })
        $r.status | Should -Be 'ok'
        $r.data.previous | Should -Be 'OLD'
        $r.data.new | Should -Be 'Z030'
        $r.state.statusbar.id | Should -Be 'SV'
    }
    It 'refuses the command field' {
        (Invoke-BridgeCommand (New-Cmd 'control.set_text' @{ id = 'wnd[0]/tbar[0]/okcd'; value = '/nSE38' })).error.code | Should -Be 'OKCODE_BLOCKED'
    }
    It 'blocks delete, release and save buttons outside a run' {
        foreach ($id in 'wnd[0]/tbar[1]/btn[14]', 'wnd[0]/tbar[1]/btn[7]', 'wnd[0]/tbar[0]/btn[11]') {
            (Invoke-BridgeCommand (New-Cmd 'control.press' @{ id = $id })).status | Should -Be 'blocked'
        }
        $script:Ses.All['wnd[0]/tbar[1]/btn[14]'].Pressed | Should -Be 0
    }
    It 'refuses transport and security transactions' {
        (Invoke-BridgeCommand (New-Cmd 'session.start_transaction' @{ tcode = 'SE09' })).error.code | Should -Be 'AGENT_HARD_DENY'
    }
    It 'rejects a changed target' {
        $t = [pscustomobject]@{ connection = 0; session = 0; sid = 'S4D'; client = '200' }
        (Invoke-BridgeCommand (New-Cmd 'session.state' -Target $t)).error.code | Should -Be 'TARGET_CHANGED'
    }
    It 'never runs a command id twice' {
        $cmd = New-Cmd 'control.set_text' @{ id = 'wnd[0]/usr/ctxtV_T052-ZTERM'; value = 'Z031' }
        (Invoke-BridgeCommand $cmd).status | Should -Be 'ok'
        $script:Ses.All['wnd[0]/usr/ctxtV_T052-ZTERM'].Text = 'MANUAL'
        (Invoke-BridgeCommand $cmd).duplicate | Should -BeTrue
        $script:Ses.All['wnd[0]/usr/ctxtV_T052-ZTERM'].Text | Should -Be 'MANUAL'
    }
    It 'enumerates the screen when GetObjectTree is unavailable' {
        $r = Invoke-BridgeCommand (New-Cmd 'screen.tree' @{ root = 'wnd[0]' })
        $r.data.source | Should -Be 'enumeration'
        ($r.data.nodes[0].children | Where-Object { $_.id -eq 'wnd[0]/usr' }).children[0].text | Should -Be 'Z031'
    }
}
