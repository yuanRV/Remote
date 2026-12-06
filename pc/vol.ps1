$ErrorActionPreference = 'Stop'
try {
  Add-Type -Path (Join-Path $PSScriptRoot 'vol.cs')
} catch {
  [Console]::Error.WriteLine($_)
  exit 1
}

while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  $line = $line.Trim()
  if ($line -eq '') { continue }
  $out = -1
  try {
    if ($line -eq 'get') {
      $out = [Audio]::GetPct()
    } elseif ($line.StartsWith('set ')) {
      $out = [Audio]::SetPct([int]$line.Substring(4))
    }
  } catch {
    $out = -1
  }
  Write-Output $out
  [Console]::Out.Flush()
}
