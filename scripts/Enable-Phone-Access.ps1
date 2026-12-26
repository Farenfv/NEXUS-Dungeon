#Requires -RunAsAdministrator
<#
Allow NEXUS Dungeon on trusted home Wi-Fi only. Run from an elevated
PowerShell window, or use Enable-Phone-Access.bat and approve Windows UAC.
Does not change the network profile, router, backend, Ollama or ComfyUI.
#>
param([string]$ResultPath = '')
$ErrorActionPreference = 'Stop'
$ruleName = 'NEXUS-Dungeon-Phone-5173'
try {
    $node = (Get-Command node.exe -ErrorAction Stop).Source
    $existing = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
    if ($existing) {
        Remove-NetFirewallRule -Name $ruleName
    }
    New-NetFirewallRule -Name $ruleName `
        -DisplayName 'NEXUS Dungeon - phone access on home Wi-Fi' `
        -Description 'Trusted private LAN only. UI/proxied API on TCP 5173; no public network or Internet access.' `
        -Direction Inbound -Action Allow -Enabled True -Profile Private `
        -Protocol TCP -LocalPort 5173 -RemoteAddress LocalSubnet `
        -Program $node -EdgeTraversalPolicy Block | Out-Null

    # Read the exact persisted target back; success is not inferred from creation.
    $rule = Get-NetFirewallRule -Name $ruleName
    $port = $rule | Get-NetFirewallPortFilter
    $address = $rule | Get-NetFirewallAddressFilter
    $app = $rule | Get-NetFirewallApplicationFilter
    $result = [ordered]@{
        success = $true
        name = $rule.Name
        enabled = [string]$rule.Enabled
        profile = [string]$rule.Profile
        direction = [string]$rule.Direction
        action = [string]$rule.Action
        protocol = [string]$port.Protocol
        localPort = [string]$port.LocalPort
        remoteAddress = @($address.RemoteAddress)
        program = $app.Program
        edgeTraversal = [string]$rule.EdgeTraversalPolicy
    }
    if ($result.enabled -ne 'True' -or $result.profile -ne 'Private' -or
        $result.action -ne 'Allow' -or $result.localPort -ne '5173' -or
        $result.remoteAddress -notcontains 'LocalSubnet') {
        throw 'Firewall readback did not match the intended private-LAN rule.'
    }
    $json = $result | ConvertTo-Json
    if ($ResultPath) { [IO.File]::WriteAllText($ResultPath, $json) }
    Write-Output $json
    Write-Host 'Phone access enabled for private networks on the local subnet.'
    exit 0
} catch {
    $json = @{ success = $false; error = $_.Exception.Message } | ConvertTo-Json
    if ($ResultPath) { [IO.File]::WriteAllText($ResultPath, $json) }
    Write-Error $_
    exit 1
}
