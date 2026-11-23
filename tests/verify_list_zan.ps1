param(
    [Parameter(Mandatory)][string]$Sdk,
    [Parameter(Mandatory)][string]$Directory,
    [Parameter(Mandatory)][ValidateRange(1, 64)][int]$SolutionCount
)

$ErrorActionPreference = 'Stop'
$compiler = Join-Path $Sdk 'build/zanc.exe'
$gate = Join-Path $Sdk 'scripts/build_gate.ps1'
$output = Join-Path $Directory 'assert-list.exe'
$sources = @((Join-Path $Directory 'assert-list.zan')) + @(foreach ($index in 0..($SolutionCount - 1)) {
    Join-Path $Directory "solution-$index.zan"
})
$arguments = $sources + @('--stdlib-path', (Join-Path $Sdk 'stdlib'), '--auto-stdlib', '--package-project', $Sdk,
    '-g', '--arc-guard', '--check-leaks', '--strict-runtime', '-o', $output)
foreach ($path in @($compiler, $gate) + $sources) {
    if (-not [IO.File]::Exists($path)) { throw "Required file is missing: $path" }
}
if ([IO.File]::Exists($output)) { throw "Compiler output already exists: $output" }

$body = {
    $start = [Diagnostics.ProcessStartInfo]::new($compiler)
    $start.WorkingDirectory = $Directory
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    foreach ($argument in $arguments) { $start.ArgumentList.Add($argument) }
    [Console]::Out.WriteLine('compilerArgv=' + (ConvertTo-Json -Compress -InputObject (@($compiler) + $arguments)))
    $process = [Diagnostics.Process]::Start($start)
    try {
        if (-not $process.WaitForExit(900000)) {
            $process.Kill($true)
            $process.WaitForExit()
            throw 'Zan export compilation timed out.'
        }
        $global:LASTEXITCODE = $process.ExitCode
    } finally {
        $process.Dispose()
    }
}.GetNewClosure()
& $gate -Name 'build' -TimeoutSec 1800 -Script $body
exit $LASTEXITCODE
