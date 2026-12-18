param(
    [Parameter(Mandatory)][string]$Python,
    [Parameter(Mandatory)][string]$Config,
    [Parameter(Mandatory)][string]$LogDirectory,
    [string]$PythonDependencies
)

$ErrorActionPreference = 'Stop'
if ($PythonDependencies) {
    $env:PYTHONPATH = $PythonDependencies
}

function Write-RunRecord($Name, $Value) {
    $path = Join-Path $LogDirectory $Name
    $temporary = "$path.pending"
    $Value | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $temporary -Encoding utf8
    Move-Item -LiteralPath $temporary -Destination $path -Force
}

$started = [DateTimeOffset]::UtcNow.ToString('o')
$record = [ordered]@{ started_at = $started; finished_at = $null; status = 'failed' }
try {
    $output = & $Python (Join-Path $PSScriptRoot 'sync-backups.py') --config $Config 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw 'Backup verification or transfer failed.'
    }
    $result = $output | ConvertFrom-Json
    $record.backups = @($result.backups).Count
    if ($result.drive) {
        $record.drive_verified = $result.drive.verified
        $record.drive_uploaded = @($result.drive.uploaded).Count
    }
    $record.finished_at = [DateTimeOffset]::UtcNow.ToString('o')
    $record.status = 'success'
    Write-RunRecord 'backup-sync-last-success.json' $record
    Write-RunRecord 'backup-sync-last-run.json' $record
} catch {
    $record.status = 'failed'
    $record.finished_at = [DateTimeOffset]::UtcNow.ToString('o')
    $record.error = 'Backup sync failed. Check the pinned backup sources and Drive configuration.'
    Write-RunRecord 'backup-sync-last-run.json' $record
    exit 1
}
