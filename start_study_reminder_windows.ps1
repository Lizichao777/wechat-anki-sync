param(
    [string]$DistroName = "",
    [string]$LinuxProjectDir = "",
    [string]$LinuxStartScript = ""
)

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

function Convert-WindowsPathToWsl {
    param([string]$Path)

    $resolvedPath = (Resolve-Path $Path).Path
    if ($resolvedPath -match '^(?<drive>[A-Za-z]):\\(?<rest>.*)$') {
        $drive = $Matches['drive'].ToLowerInvariant()
        $rest = ($Matches['rest'] -replace '\\', '/').Trim('/')
        if ([string]::IsNullOrWhiteSpace($rest)) {
            return "/mnt/$drive"
        }
        return "/mnt/$drive/$rest"
    }

    throw "Could not convert Windows path to a WSL path automatically: $Path"
}

function Quote-BashSingle {
    param([string]$Value)

    return "'" + $Value.Replace("'", "'\"'\"'") + "'"
}

if ([string]::IsNullOrWhiteSpace($LinuxProjectDir)) {
    $LinuxProjectDir = Convert-WindowsPathToWsl -Path $scriptDir
}

if ([string]::IsNullOrWhiteSpace($LinuxStartScript)) {
    $LinuxStartScript = "$LinuxProjectDir/start_study_reminder.sh"
}

$linuxCommand = "cd $(Quote-BashSingle $LinuxProjectDir) && chmod +x $(Quote-BashSingle $LinuxStartScript) && $(Quote-BashSingle $LinuxStartScript)"
$wslArgs = @()
if (-not [string]::IsNullOrWhiteSpace($DistroName)) {
    $wslArgs += @("-d", $DistroName)
}
$wslArgs += @("bash", "-lc", $linuxCommand)

$process = Start-Process `
    -FilePath "wsl.exe" `
    -ArgumentList $wslArgs `
    -WindowStyle Hidden `
    -Wait `
    -PassThru

exit $process.ExitCode
