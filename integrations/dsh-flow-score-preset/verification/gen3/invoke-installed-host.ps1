param([Parameter(Mandatory)][string]$Portable, [Parameter(Mandatory)][string[]]$CliArguments, [string]$Log)
$ErrorActionPreference = 'Stop'
$lab = Split-Path -Parent $PSScriptRoot
$work = Join-Path $lab 'isolated'
$entry = Join-Path $Portable 'resources\app.asar\dsh\node_modules\@deepseek-ai\dsh-desktop-host\lib\cli.js'
$run = [System.Diagnostics.ProcessStartInfo]::new()
$run.FileName = Join-Path $Portable 'DeepSeek Harness.exe'
$run.UseShellExecute = $false
$run.CreateNoWindow = $true
$run.RedirectStandardOutput = $true
$run.RedirectStandardError = $true
$run.WorkingDirectory = Join-Path $PSScriptRoot 'fixture-workspace'
$run.Environment.Clear()
foreach ($name in 'PATH', 'PATHEXT', 'SystemRoot', 'WINDIR', 'ProgramFiles', 'ProgramW6432', 'ProgramFiles(x86)', 'ProgramData', 'ComSpec') {
  $value = [Environment]::GetEnvironmentVariable($name)
  if ($null -ne $value) { $run.Environment[$name] = $value }
}
$run.Environment['ELECTRON_RUN_AS_NODE'] = '1'
$run.Environment['DSH_HOME'] = Join-Path $work 'dsh-home'
$run.Environment['DSH_AGENTS_HOME'] = Join-Path $work 'dsh-agents'
$run.Environment['DSH_TELEMETRY_DISABLED'] = '1'
$run.Environment['USERPROFILE'] = Join-Path $work 'os-home'
$run.Environment['APPDATA'] = Join-Path $work 'os-home\AppData\Roaming'
$run.Environment['LOCALAPPDATA'] = Join-Path $work 'os-home\AppData\Local'
$run.Environment['TEMP'] = Join-Path $work 'tmp'
$run.Environment['TMP'] = Join-Path $work 'tmp'
$run.Environment['TMPDIR'] = Join-Path $work 'tmp'
$run.Environment['npm_config_cache'] = Join-Path $work 'npm-cache'
$run.ArgumentList.Add('--expose-internals')
$run.ArgumentList.Add($entry)
foreach ($arg in $CliArguments) { $run.ArgumentList.Add($arg) }
$process = [System.Diagnostics.Process]::Start($run)
$stdout = $process.StandardOutput.ReadToEndAsync()
$stderr = $process.StandardError.ReadToEndAsync()
$process.WaitForExit()
$output = $stdout.GetAwaiter().GetResult()
$diagnostics = $stderr.GetAwaiter().GetResult()
if ($Log) {
  [System.IO.File]::WriteAllText($Log, $output + $diagnostics)
} else {
  [Console]::Out.Write($output)
  [Console]::Error.Write($diagnostics)
}
exit $process.ExitCode
