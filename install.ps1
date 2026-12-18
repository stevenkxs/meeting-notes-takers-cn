<#
Installs the meeting notes team. Run from the folder you cloned:  .\install.ps1
You choose where the tool lives and where the notes go (default: a "notes" folder inside the tool folder).
The agent files in .\agents hold <TOOL_DIR> and <AGENTS_DIR> placeholders; this script
fills in <TOOL_DIR>, <NOTES_DIR> and <AGENTS_DIR> with your paths and writes the result to your Kiro user agents folder.
#>
param(
    [string]$ToolDir,
    [string]$NotesDir,
    [string]$KbDir,
    [string]$AgentsDir = (Join-Path $env:USERPROFILE ".kiro\agents"),
    [switch]$RegisterTask
)
$ErrorActionPreference = "Stop"
$src = $PSScriptRoot

if (-not $ToolDir) {
    $default = Join-Path $env:USERPROFILE "Documents\Meeting Notes"
    $answer = Read-Host "Tool folder [$default]"
    $ToolDir = if ($answer) { $answer } else { $default }
}
if (-not $NotesDir) {
    $default = Join-Path $ToolDir "notes"
    $answer = Read-Host "Notes folder (transcripts, Q&A and minutes) [$default]"
    $NotesDir = if ($answer) { $answer } else { $default }
}
if (-not $KbDir) {
    $default = Join-Path $ToolDir "knowledge"
    $answer = Read-Host "Knowledge base folder for meeting-answer-cn, for example an Obsidian vault [$default]"
    $KbDir = if ($answer) { $answer } else { $default }
}
$KbDir = [IO.Path]::GetFullPath($KbDir).TrimEnd('\')
$ToolDir = [IO.Path]::GetFullPath($ToolDir).TrimEnd('\')
$NotesDir = [IO.Path]::GetFullPath($NotesDir).TrimEnd('\')
$AgentsDir = [IO.Path]::GetFullPath($AgentsDir).TrimEnd('\')

# 1. Tool files (skipped when you run the script from the chosen folder already).
New-Item -ItemType Directory -Force $ToolDir, $NotesDir, $AgentsDir, $KbDir | Out-Null
if ($ToolDir -ne $src.TrimEnd('\')) {
    Get-ChildItem $src -File | Where-Object { $_.Extension -in ".py", ".ps1", ".txt", ".md" -and $_.Name -ne "notes_dir.txt" } |
        ForEach-Object { Copy-Item $_.FullName $ToolDir -Force }
}

# 2. Agent files: fill in the placeholders. JSON needs doubled backslashes.
foreach ($f in Get-ChildItem (Join-Path $src "agents") -File) {
    $text = [IO.File]::ReadAllText($f.FullName)
    $tool, $agents, $notes, $kb = $ToolDir, $AgentsDir, $NotesDir, $KbDir
    if ($f.Extension -eq ".json") { $tool, $agents, $notes, $kb = $tool.Replace('\', '\\'), $agents.Replace('\', '\\'), $notes.Replace('\', '\\'), $kb.Replace('\', '\\') }
    $text = $text.Replace("<TOOL_DIR>", $tool).Replace("<AGENTS_DIR>", $agents).Replace("<NOTES_DIR>", $notes).Replace("<KB_DIR>", $kb)
    $dest = Join-Path $AgentsDir $f.Name
    # Keep your own glossary: back up an existing file before replacing it.
    if (Test-Path $dest) { Copy-Item $dest "$dest.bak" -Force; Write-Host "Backed up $($f.Name) to $($f.Name).bak" }
    [IO.File]::WriteAllText($dest, $text, (New-Object Text.UTF8Encoding $false))
}
# The watcher reads this file; the agents get the path written into them above.
[IO.File]::WriteAllText((Join-Path $ToolDir "notes_dir.txt"), $NotesDir, (New-Object Text.UTF8Encoding $false))
Write-Host "Tool folder:   $ToolDir"
Write-Host "Notes folder:  $NotesDir"
Write-Host "Agents folder: $AgentsDir"
Write-Host "Knowledge base: $KbDir  (meeting-answer-cn reads it; put your notes there or point -KbDir at your vault)"

# 3. Optional: start the call watcher at every logon.
if ($RegisterTask) {
    $py = (Get-Command pythonw -ErrorAction Stop).Source
    $a = New-ScheduledTaskAction -Execute $py -Argument "`"$ToolDir\call_watcher.py`"" -WorkingDirectory $ToolDir
    $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName MeetingNotesCallWatcher -Action $a -Settings $s `
        -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME") | Out-Null
    Start-ScheduledTask MeetingNotesCallWatcher
    Write-Host "Scheduled task MeetingNotesCallWatcher registered and started."
}
Write-Host "`nNext: cd `"$ToolDir`"; pip install -r requirements.txt"
if (-not $RegisterTask) { Write-Host "Optional: re-run with -RegisterTask to start the call watcher at logon." }
