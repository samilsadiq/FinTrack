# fintrack for Windows: fetches the latest bank transactions, opens the dashboard
# (http://localhost:8501) and stops - closing this window - about 15 seconds after
# you close the dashboard tab. Started by the "Finance Dashboard" Desktop shortcut.
$env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
Set-Location (Split-Path -Parent $PSScriptRoot)
$Port = 8501
$IdleLimit = 15   # seconds with no dashboard tab open before shutting down (a reload takes ~2)

function Get-ServerPid {
    (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1).OwningProcess
}

$old = Get-ServerPid
if ($old) {
    Write-Host "Restarting the dashboard..."
    Stop-Process -Id $old -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 1
}

Write-Host "Fetching the latest transactions from your banks (about 10-30 seconds)..."
uv run fintrack sync
if ($LASTEXITCODE -eq 0) { Write-Host "Up to date." }
else { Write-Host "Sync didn't fully work; showing what's already saved. Details: data\logs\sync.log" }

$app = Start-Process -FilePath "uv" -ArgumentList "run", "streamlit", "run", "app/dashboard.py" -NoNewWindow -PassThru
Write-Host "Dashboard running. Close its browser tab and this window closes too."

$seen = $false
$idle = 0
while (-not $app.HasExited) {
    Start-Sleep -Seconds 3
    if (-not (Get-ServerPid)) { continue }
    # Server-side sockets of open dashboard tabs (browser connections to port 8501)
    $conns = @(Get-NetTCPConnection -LocalPort $Port -State Established -ErrorAction SilentlyContinue).Count
    if ($conns -gt 0) { $seen = $true; $idle = 0 }
    elseif ($seen) {
        $idle += 3
        if ($idle -ge $IdleLimit) { break }
    }
}

Write-Host "Browser tab closed: stopping the dashboard."
$srv = Get-ServerPid
if ($srv) { Stop-Process -Id $srv -Force -ErrorAction SilentlyContinue }
if (-not $app.HasExited) { Stop-Process -Id $app.Id -Force -ErrorAction SilentlyContinue }
