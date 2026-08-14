# Bring the existing AI Debate console (port 8765) to the foreground.
$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Collections.Generic;

public static class DebateWindowFocus {
  public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

  [DllImport("user32.dll")]
  public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

  [DllImport("user32.dll")]
  public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

  [DllImport("user32.dll")]
  public static extern bool IsWindowVisible(IntPtr hWnd);

  [DllImport("user32.dll", CharSet = CharSet.Unicode)]
  public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

  [DllImport("user32.dll")]
  public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

  [DllImport("user32.dll")]
  public static extern bool SetForegroundWindow(IntPtr hWnd);

  [DllImport("user32.dll")]
  public static extern bool IsIconic(IntPtr hWnd);

  public const int SW_RESTORE = 9;
  public const int SW_SHOW = 5;

  public static IntPtr FindVisibleWindowForPid(uint pid) {
    IntPtr found = IntPtr.Zero;
    EnumWindows((hWnd, lParam) => {
      if (!IsWindowVisible(hWnd)) return true;
      uint windowPid;
      GetWindowThreadProcessId(hWnd, out windowPid);
      if (windowPid != pid) return true;
      var title = new StringBuilder(512);
      GetWindowText(hWnd, title, title.Capacity);
      if (title.Length == 0) return true;
      found = hWnd;
      return false;
    }, IntPtr.Zero);
    return found;
  }
}
"@

function Get-ListenerPid {
  $connections = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
  if (-not $connections) { return $null }
  $pidCandidate = @(
    $connections |
      Select-Object -ExpandProperty OwningProcess -Unique |
      Where-Object { $_ -and $_ -gt 0 }
  ) | Select-Object -First 1
  return $pidCandidate
}

function Get-ProcessAncestry([int]$ProcessId) {
  $chain = New-Object System.Collections.Generic.List[int]
  $current = $ProcessId
  for ($i = 0; $i -lt 8 -and $current -gt 0; $i++) {
    if ($chain.Contains($current)) { break }
    $chain.Add($current) | Out-Null
    $row = Get-CimInstance Win32_Process -Filter "ProcessId=$current" -ErrorAction SilentlyContinue
    if (-not $row -or -not $row.ParentProcessId) { break }
    $current = [int]$row.ParentProcessId
  }
  return $chain
}

$listenerPid = Get-ListenerPid
if (-not $listenerPid) {
  Write-Output "NO_LISTENER"
  exit 2
}

$window = [IntPtr]::Zero
foreach ($candidatePid in (Get-ProcessAncestry -ProcessId $listenerPid)) {
  $window = [DebateWindowFocus]::FindVisibleWindowForPid([uint32]$candidatePid)
  if ($window -ne [IntPtr]::Zero) { break }

  try {
    $proc = Get-Process -Id $candidatePid -ErrorAction Stop
    if ($proc.MainWindowHandle -ne [IntPtr]::Zero) {
      $window = $proc.MainWindowHandle
      break
    }
  } catch {}
}

if ($window -eq [IntPtr]::Zero) {
  Write-Output "NO_WINDOW:$listenerPid"
  exit 3
}

if ([DebateWindowFocus]::IsIconic($window)) {
  [void][DebateWindowFocus]::ShowWindow($window, [DebateWindowFocus]::SW_RESTORE)
} else {
  [void][DebateWindowFocus]::ShowWindow($window, [DebateWindowFocus]::SW_SHOW)
}
[void][DebateWindowFocus]::SetForegroundWindow($window)
Write-Output "FOCUSED:$listenerPid"
exit 0
