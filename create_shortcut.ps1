$ErrorActionPreference = 'Stop'
$launcherDirectory = $PSScriptRoot
$workspaceDirectory = Split-Path -Parent $launcherDirectory
$comfyDirectory = Split-Path -Parent $workspaceDirectory
$pythonExecutable = Join-Path $comfyDirectory 'QwenImage21_python\pythonw.exe'
$iconFile = Join-Path $launcherDirectory 'static\launcher.ico'
$shortcutFile = Join-Path $workspaceDirectory 'ComfyUI 启动器.lnk'
if (!(Test-Path -LiteralPath $pythonExecutable) -or !(Test-Path -LiteralPath $iconFile)) {
    throw 'Launcher Python or icon file was not found.'
}
$shortcutShell = New-Object -ComObject WScript.Shell
$launcherShortcut = $shortcutShell.CreateShortcut($shortcutFile)
$launcherShortcut.TargetPath = $pythonExecutable
$launcherShortcut.Arguments = '"' + (Join-Path $launcherDirectory 'launcher.py') + '"'
$launcherShortcut.WorkingDirectory = $workspaceDirectory
$launcherShortcut.IconLocation = $iconFile + ',0'
$launcherShortcut.Description = 'ComfyUI Launcher'
$launcherShortcut.WindowStyle = 1
$launcherShortcut.Save()
Write-Output $shortcutFile
