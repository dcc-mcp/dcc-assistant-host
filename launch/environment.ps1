# Configure this process and its future children only. No persistent environment changes.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("maya", "houdini", "3dsmax", "blender", "unreal")]
    [string]$HostName,
    [ValidateSet("Desktop", "Standalone")]
    [string]$Mode = "Desktop"
)

$ErrorActionPreference = "Stop"
$kit = Split-Path -Parent $PSScriptRoot
$modules = Join-Path $kit "python"
$entry = Join-Path $PSScriptRoot ("open_" + $HostName.ToLowerInvariant() + ".py")
if (-not (Test-Path -LiteralPath $entry -PathType Leaf)) {
    throw "This kit does not contain the selected assistant."
}
if ($kit.Contains(";")) {
    throw "Install the kit into a directory without a semicolon."
}
if ($Mode -eq "Standalone" -and -not (Test-Path -LiteralPath (
    Join-Path $modules "dcc_assistant_host\_native\dcc-buddy-service.exe") -PathType Leaf)) {
    throw "Standalone mode needs the DCC Buddy service kit."
}
function Add-BuddyProcessPath([string]$Name, [string]$Value, [string]$Default = "") {
    $old = [Environment]::GetEnvironmentVariable($Name, "Process")
    if (-not $old) { $old = $Default }
    $items = @($old -split ";" | Where-Object { $_ -and $_ -ne $Value })
    [Environment]::SetEnvironmentVariable($Name, (@($Value) + $items -join ";"), "Process")
}
Add-BuddyProcessPath "PYTHONPATH" $modules
switch ($HostName) {
    "maya" { Add-BuddyProcessPath "MAYA_PLUG_IN_PATH" (Join-Path $modules "maya_assistant\plug_ins") }
    "houdini" { Add-BuddyProcessPath "HOUDINI_PATH" (Join-Path $modules "houdini_assistant\houdini") "&" }
    "unreal" { Add-BuddyProcessPath "UE_PYTHONPATH" $modules }
}
$env:DCC_BUDDY_AUTOSTART = if ($Mode -eq "Standalone") { "1" } else { "0" }
if ($Mode -eq "Desktop" -and $env:DCC_BUDDY_LAUNCH_DESKTOP -ne "0") {
    $env:DCC_BUDDY_LAUNCH_DESKTOP = "1"
}
Write-Output "Start $HostName from this terminal. Run the following file on its UI thread."
Write-Output $entry
