# Instala a ponte Blood no Windows: pasta privada, binario em bin\ponte.exe,
# banco via `ponte create` e Tarefa Agendada PonteBlood no logon com reinicio.
# Uso:
#   powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 -PonteExe .\ponte.exe -Config .\config.json
#   powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 -Uninstall
param(
    [string]$PonteExe = "",
    [string]$Config = "",
    [string]$Root = $(Join-Path $env:LOCALAPPDATA "ponte-blood"),
    [string]$TaskName = "PonteBlood",
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "UNINSTALL_OK tarefa=$TaskName removida (dados e config ficaram em $Root)"
    exit 0
}

if (-not $PonteExe -or -not $Config) {
    Write-Error "uso: instalar-windows.ps1 -PonteExe <ponte.exe> -Config <config.json> [-Root <pasta>]"
    exit 2
}
if (-not (Test-Path -LiteralPath $PonteExe -PathType Leaf)) { throw "binario nao encontrado: $PonteExe" }
if (-not (Test-Path -LiteralPath $Config -PathType Leaf)) { throw "config nao encontrada: $Config" }

$Root = [System.IO.Path]::GetFullPath($Root)
$binDir = Join-Path $Root "bin"
$secretsDir = Join-Path $Root "secrets"
$commandsDir = Join-Path $Root "commands"
$destExe = Join-Path $binDir "ponte.exe"
$destCfg = Join-Path $Root "config.json"
$logPath = Join-Path $Root "ponte.log"

# Pasta privada antes de qualquer arquivo: DACL protegida so com usuario atual,
# SYSTEM e Administrators, com heranca para os filhos (inclui bin/ e banco).
if (-not (Test-Path -LiteralPath $Root)) {
    New-Item -ItemType Directory -Path $Root | Out-Null
}
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
& icacls $Root /inheritance:r /grant:r "*${sid}:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "icacls falhou na raiz $Root" }

New-Item -ItemType Directory -Force -Path $binDir, $secretsDir, $commandsDir | Out-Null
Copy-Item -LiteralPath $PonteExe -Destination $destExe -Force
if (-not (Test-Path -LiteralPath $destCfg)) {
    Copy-Item -LiteralPath $Config -Destination $destCfg
}

# `ponte create` confere a pasta/config privadas e cria o banco ponte.sqlite.
& $destExe create $Root
if ($LASTEXITCODE -ne 0) { throw "ponte create falhou (rc=$LASTEXITCODE); veja a config e a DACL de $Root" }

$action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument ("/c `"`"$destExe`" run `"$Root`" >> `"$logPath`" 2>&1`"")
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null

Write-Output "INSTALL_OK tarefa=$TaskName raiz=$Root binario=$destExe config=$destCfg log=$logPath"
Write-Output "edite canais/enderecos e segredos em $secretsDir (secrets/<id>.output, <id>.input, <id>.totp)"
Write-Output "remocao: powershell -ExecutionPolicy Bypass -File .\instalar-windows.ps1 -Uninstall -Root `"$Root`""
