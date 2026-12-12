param(
 [string]$SourceDocument, [string]$Stage, [string]$OldCli,
 [Parameter(Mandatory)][string]$Cli,
 [string]$OldPreset,
 [Parameter(Mandatory)][string]$NewPreset,
 [Parameter(Mandatory)][string]$NewRoot,
 [string]$SoulXConfig, [switch]$RenderSoulX,
 [string]$App="$env:LOCALAPPDATA\Programs\DeepSeek Harness"
)
$ErrorActionPreference='Stop'
if(-not [System.IO.Path]::IsPathFullyQualified($NewRoot) -or (Test-Path -LiteralPath $NewRoot)){throw 'Pass a fresh absolute scratch directory'}
$NewRoot=[System.IO.Path]::GetFullPath($NewRoot)
if([System.IO.DriveInfo]::new([System.IO.Path]::GetPathRoot($NewRoot)).AvailableFreeSpace -lt 100MB){throw 'Insufficient free space'}
if($RenderSoulX -and -not $SoulXConfig){throw 'RenderSoulX requires a local SoulXConfig'}
if($SoulXConfig){
  if(-not $SourceDocument -or $Stage){throw 'SoulX verification requires SourceDocument and no Stage'}
  if($SoulXConfig -notmatch '^[a-z]:[\\/]'){throw 'Use a local absolute SoulX config path'}
  $files=@($Cli,$NewPreset,$SourceDocument,$SoulXConfig)
  if($OldCli){$files+=$OldCli}
  $phases=@('soulx')
}elseif($SourceDocument){
  if(-not $Stage){throw 'Song verification requires the output directory of verify_gen3.py'}
  $files=@($Cli,$NewPreset,$SourceDocument,"$Stage\verification.json","$Stage\round-1.json","$Stage\round-2.json")
  $phases=@('song')
}else{
  if(-not $OldCli -or -not $OldPreset){throw 'Supply the previous CLI and preset to check upgrades'}
  $files=@($OldCli,$Cli,$OldPreset,$NewPreset)
  $phases=@('legacy','surface','gen3','reopen')
}
foreach ($file in $files){if(-not (Test-Path -LiteralPath $file -PathType Leaf)){throw "Missing $file"}}
$target=Join-Path $NewRoot delivery
$lab=Join-Path $NewRoot isolated
$homePath=Join-Path $lab dsh-home
$prof='flow-gen3-upgrade'
$env:TEMP=$env:TMP=$env:TMPDIR="$lab\tmp"
$env:npm_config_cache="$lab\npm-cache"
$env:UV_CACHE_DIR="$lab\uv-cache"
foreach($dir in @("$lab\os-home\AppData\Roaming","$lab\os-home\AppData\Local","$lab\dsh-agents","$homePath\flow-score-production","$target\fixture-workspace","$target\receipts",$env:TEMP,$env:npm_config_cache,$env:UV_CACHE_DIR)){[void](New-Item -ItemType Directory -Force $dir)}
foreach($file in 'invoke-installed-host.ps1','verify-installed-host.mjs','host-probe.mjs','legacy-fixture.json','gen2-fixture.json'){Copy-Item -LiteralPath "$PSScriptRoot\$file" -Destination $target}
$run="$target\invoke-installed-host.ps1"
& $run -Portable $App -CliArguments @('--version') -Log "$lab\version.log"
if ($LASTEXITCODE -or (Get-Content -Raw "$lab\version.log").Trim() -ne '0.2.2-rc.5'){throw 'Expected DSH 0.2.2-rc.5'}
& $run -Portable $App -CliArguments @('--profile',$prof,'--from-default-profile','web','--dump-config') -Log "$lab\config.log"
if($LASTEXITCODE){throw 'Profile creation failed'}
foreach($phase in $phases){
  $package=if($phase -eq 'legacy'){$OldPreset}else{$NewPreset}
  $exe=if($phase -in 'legacy','surface'){$OldCli}else{$Cli}
  if($phase -in 'legacy','surface','song','soulx'){
    & $run -Portable $App -CliArguments @('plugin','--profile',$prof,'add',$package,'--store-dir',"$lab\pnpm-store",'--offline','--config.auto-install-peers=false','--ignore-scripts') -Log "$target\receipts\$phase-install.log"
    if($LASTEXITCODE){throw "Install failed in $phase"}
  }
  @{flowExecutable=$exe}|ConvertTo-Json|Set-Content -Encoding utf8NoBOM "$homePath\flow-score-production\runtime.json"
  if($phase -eq 'soulx'){
    $action=if($RenderSoulX){'render'}else{'compile'}
    node "$target\verify-installed-host.mjs" $phase $App $package $exe $SourceDocument $SoulXConfig $action $OldCli
  }else{
    node "$target\verify-installed-host.mjs" $phase $App $package $exe $SourceDocument $Stage
  }
  if($LASTEXITCODE){throw "Verification failed in $phase"}
}
