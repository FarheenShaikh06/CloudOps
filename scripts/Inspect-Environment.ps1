$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$os = Get-CimInstance Win32_OperatingSystem
$cpu = Get-CimInstance Win32_Processor
$machine = Get-CimInstance Win32_ComputerSystem
$inventory = [ordered]@{
    observedAt = (Get-Date).ToUniversalTime().ToString('o')
    os = $os.Caption
    osVersion = $os.Version
    cpu = $cpu.Name
    cores = $cpu.NumberOfCores
    logicalProcessors = $cpu.NumberOfLogicalProcessors
    hypervisorPresent = $machine.HypervisorPresent
    firmwareVirtualizationReported = $cpu.VirtualizationFirmwareEnabled
    usableMemoryKiB = $os.TotalVisibleMemorySize
    freeMemoryKiB = $os.FreePhysicalMemory
    disks = @(Get-PSDrive -PSProvider FileSystem | Where-Object Free | Select-Object Name,Used,Free)
    tools = @(Get-Command docker,kind,kubectl,git,gh,python,node,npm,wsl -ErrorAction SilentlyContinue | Select-Object Name,Source)
}
$inventory | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $root 'evidence/environment.json') -Encoding utf8
$inventory | ConvertTo-Json -Depth 5
