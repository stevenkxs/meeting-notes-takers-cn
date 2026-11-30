# Print the text of Windows Live Captions as one JSON string per line, every -Interval seconds.
# Started by livecaptions.py. First line is READY, or FAIL if the Live Captions window is not found within 15 s.
# Reopens Live Captions if it is closed mid-meeting. Exits when -ParentPid (the recorder) exits.
param([int]$ParentPid = 0, [double]$Interval = 0.5)
[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$A = [System.Windows.Automation.AutomationElement]
$Scope = [System.Windows.Automation.TreeScope]
$byId = New-Object System.Windows.Automation.PropertyCondition($A::AutomationIdProperty, 'CaptionsTextBlock')
$exe = "$env:WINDIR\System32\LiveCaptions.exe"
$lastStart = [datetime]::MinValue
function Get-Window {
  $p = Get-Process LiveCaptions -ErrorAction SilentlyContinue | Select-Object -First 1
  if (-not $p) {
    if (((Get-Date) - $script:lastStart).TotalSeconds -gt 10) { Start-Process $exe; $script:lastStart = Get-Date }
    return $null
  }
  $byPid = New-Object System.Windows.Automation.PropertyCondition($A::ProcessIdProperty, $p.Id)
  return $A::RootElement.FindFirst($Scope::Children, $byPid)
}
$w = $null; $deadline = (Get-Date).AddSeconds(15)
while (-not $w -and (Get-Date) -lt $deadline) { $w = Get-Window; if (-not $w) { Start-Sleep 1 } }
if (-not $w) { [Console]::Out.WriteLine('FAIL'); exit 1 }
[Console]::Out.WriteLine('READY'); [Console]::Out.Flush()
while (-not $ParentPid -or (Get-Process -Id $ParentPid -ErrorAction SilentlyContinue)) {
  # The caption box only exists once speech starts ("Ready to show live captions" before that),
  # and is replaced if Live Captions restarts, so look it up on every poll.
  try {
    $w = Get-Window
    if ($w) {
      $tb = $w.FindFirst($Scope::Descendants, $byId)
      if ($tb) { [Console]::Out.WriteLine((ConvertTo-Json -Compress $tb.Current.Name)); [Console]::Out.Flush() }
    }
  } catch { }  # window closed mid-read: found or reopened next poll
  Start-Sleep -Milliseconds ($Interval * 1000)
}
