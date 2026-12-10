# Creates "Finance Dashboard" on your Windows Desktop. Run once from the project folder:
#   powershell -ExecutionPolicy Bypass -File scripts\install_shortcut.ps1
# Double-click the shortcut to fetch the latest transactions and open the dashboard; it closes
# itself about 15 seconds after you close the dashboard tab. Run this again if you move the folder.
$project = Split-Path -Parent $PSScriptRoot
$script = Join-Path $project "scripts\finance_dashboard.ps1"
$desktop = [Environment]::GetFolderPath("Desktop")   # also right when Desktop is synced to OneDrive
$link = Join-Path $desktop "Finance Dashboard.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$script`""
$shortcut.WorkingDirectory = $project
$shortcut.Description = "Sync bank transactions and open the fintrack dashboard"
$shortcut.Save()
Write-Host "Created: $link"
