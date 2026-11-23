#requires -Version 7.0
<#
.SYNOPSIS
Build both native Zan variants and run their selftests without Python.
.DESCRIPTION
The default config is feature-expansion-a.json and the replaceable output is build/current.
Only declared generated files are replaced; unknown files are preserved. BuildOnly reports
'built', not 'passed'. SkipBuild verifies current's recorded source/runner/tool/executable hashes.
Research requires Experiment and an explicit, fresh build/runs/<name> Output. ActiveSampling
selects bounded label acquisition; KnowledgeRevision selects verified replacement of prior rules.
ProgramLearning selects the independent structure-program course and student configuration.
RequirementLearning selects supervised compositional grammar rules and text-only requests.
RequirementInduction selects primitive and binding inference from input-output examples.
RequirementMethodLearning selects the independent requirement-method learning experiment.
ListLearning defaults to config/list-learning.json. Use config/list-learning-active.json for schema 2 and its additional fixed checkpoint benchmark.
RequirementScale defaults to config/requirement-scale.json and records process metrics for
its native experiment and each index benchmark.
These modes are mutually exclusive. IndependentVerify enables optional Python checks;
DebugVerify and Reference also enable them.
Reference applies to legacy experiments and must name an unpacked, read-only archive.
Legacy invocations no longer train implicitly.
.EXAMPLE
pwsh -NoProfile -File scripts/run.ps1
.EXAMPLE
pwsh -NoProfile -File scripts/run.ps1 -Experiment -Output build/runs/expansion-a -IndependentVerify -DebugVerify
.EXAMPLE
pwsh -NoProfile -File scripts/run.ps1 -Experiment -RequirementMethodLearning -IndependentVerify -DebugVerify -Output build/runs/requirement-method-learning
#>
[CmdletBinding()]
param(
    [string]$Config = (Join-Path $PSScriptRoot '../config/feature-expansion-a.json'),
    [string]$Sdk = 'D:/project/zan-lang',
    [string]$Output,
    [switch]$Experiment,
    [switch]$ActiveSampling,
    [switch]$KnowledgeRevision,
    [switch]$ProgramLearning,
    [switch]$RequirementLearning,
    [switch]$RequirementInduction,
    [switch]$RequirementMethodLearning,
    [switch]$ListLearning,
    [switch]$RequirementScale,
    [switch]$IndependentVerify,
    [switch]$SelftestOnly,
    [switch]$BuildOnly,
    [switch]$SkipBuild,
    [switch]$DebugVerify,
    [switch]$DisableArcGuard,
    [string]$Reference
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$BuildRoot = Join-Path $ProjectRoot 'build'
$Current = Join-Path $BuildRoot 'current'
$Runs = Join-Path $BuildRoot 'runs'
$Utf8 = [Text.UTF8Encoding]::new($false)
# Emit the UTF-8 bytes expected by subprocess capture.
[Console]::OutputEncoding = $Utf8
$OutputEncoding = $Utf8
$RunOutput = $null
$Manifest = $null
$KnownFiles = @(
    'runner.json', 'config.json', 'agent-debug.exe', 'agent.exe',
    'agent-debug.exe.o', 'agent.exe.o', 'agent-debug.exe.icon.o', 'agent.exe.icon.o',
    'selftest-development.json', 'selftest-release.json',
    'logs/format.log', 'logs/check-format.log', 'logs/build-development.log', 'logs/build-release.log',
    'logs/selftest-development.log', 'logs/selftest-release.log', 'logs/experiment-release.log',
    'logs/python-tooling.log', 'logs/python-format.log', 'logs/python-lint.log', 'logs/python-syntax.log',
    'logs/architecture.log', 'logs/verify-release.log', 'logs/verify-development.log',
    'logs/verify-reference.log', 'logs/analysis.log'
)

function Get-FullPath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'A nonempty path is required.' }
    if ($Path -eq '~' -or $Path.StartsWith('~/') -or $Path.StartsWith('~\')) {
        $Path = Join-Path ([Environment]::GetFolderPath('UserProfile')) $Path.Substring(1).TrimStart('/', '\')
    }
    return [IO.Path]::GetFullPath($Path, $ProjectRoot)
}

function Test-SamePath([string]$Left, [string]$Right) {
    return [string]::Equals($Left, $Right, [StringComparison]::OrdinalIgnoreCase)
}

function Assert-PlainPath([string]$Path) {
    # Check ancestors too: a normal leaf under a junction can still write outside build/.
    for ($part = $Path; $part; $part = [IO.Path]::GetDirectoryName($part)) {
        $item = Get-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
        if ($null -ne $item) {
            $linkType = $item.PSObject.Properties['LinkType']
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                ($null -ne $linkType -and $linkType.Value)) {
                throw "Refusing a linked path: $part"
            }
        }
    }
}

function Assert-File([string]$Path) {
    Assert-PlainPath $Path
    if (-not [IO.File]::Exists($Path) -or ([IO.FileInfo]::new($Path)).Length -eq 0) {
        throw "Expected a nonempty file: $Path"
    }
}

function Get-Identity([string]$Path) {
    Assert-File $Path
    return [ordered]@{ path = $Path; sha256 = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant(); bytes = ([IO.FileInfo]::new($Path)).Length }
}

function Read-Object([string]$Path, [byte[]]$Snapshot = $null) {
    if ($null -eq $Snapshot) {
        Assert-File $Path
        $text = [IO.File]::ReadAllText($Path)
    } else {
        $reader = [IO.StreamReader]::new([IO.MemoryStream]::new($Snapshot))
        try { $text = $reader.ReadToEnd() } finally { $reader.Dispose() }
    }
    $document = ConvertFrom-Json -AsHashtable -InputObject $text
    if ($document -isnot [Collections.IDictionary] -or $document.Count -eq 0) {
        throw "Expected a nonempty JSON object: $Path"
    }
    return $document
}

function Assert-OutputPath([string]$Path, [bool]$Research) {
    if ($Research) {
        $name = [IO.Path]::GetFileName($Path)
        if (-not (Test-SamePath ([IO.Path]::GetDirectoryName($Path)) $Runs) -or
            $name -notmatch '^[A-Za-z0-9][A-Za-z0-9._-]*$' -or $name.EndsWith('.')) {
            throw 'Research Output must be one named directory directly under build/runs/, for example build/runs/expansion-a.'
        }
    } elseif (-not (Test-SamePath $Path $Current)) {
        throw 'Daily output is fixed at build/current.'
    }
    Assert-PlainPath $Path
}

function Assert-OwnedFile([string]$Relative) {
    if ($Relative -notin $KnownFiles) { throw "Not a declared generated file: $Relative" }
    Assert-OutputPath $RunOutput (-not (Test-SamePath $RunOutput $Current))
    $path = Join-Path $RunOutput $Relative
    Assert-PlainPath $path
    if ([IO.Directory]::Exists($path)) { throw "Expected a generated file, found a directory: $path" }
    return $path
}

function Save-Manifest {
    $path = Assert-OwnedFile 'runner.json'
    [IO.File]::WriteAllText($path, (ConvertTo-Json -Depth 30 -InputObject $Manifest) + "`n", $Utf8)
    Assert-File $path
}

function Get-Sources {
    $main = Join-Path $ProjectRoot 'src/Main.zan'
    Assert-File $main
    [string[]]$others = @(Get-ChildItem -LiteralPath (Join-Path $ProjectRoot 'src') -Recurse -File -Filter '*.zan' |
        ForEach-Object { if (-not (Test-SamePath $_.FullName $main)) { $_.FullName } })
    [Array]::Sort($others, [StringComparer]::OrdinalIgnoreCase)
    foreach ($path in @($main) + $others) { Assert-File $path; $path }
}

function Get-SourceHashes([string[]]$Sources) {
    $hashes = [ordered]@{}
    foreach ($path in $Sources) {
        $key = [IO.Path]::GetRelativePath($ProjectRoot, $path).Replace('\', '/')
        $hashes[$key] = (Get-Identity $path).sha256
    }
    return $hashes
}

function Assert-Hashes($Recorded, $Actual, [string]$Label) {
    if ($Recorded -isnot [Collections.IDictionary] -or $Recorded.Count -ne $Actual.Count) {
        throw "$Label set differs from the recorded build; run without -SkipBuild."
    }
    foreach ($key in $Actual.Keys) {
        if (-not $Recorded.Contains($key) -or $Recorded[$key] -cne $Actual[$key]) {
            throw "$Label hash differs: $key; run without -SkipBuild."
        }
    }
}

function Get-CompilerArguments([string[]]$Sources, [string]$SdkPath, [string]$Variant, [string]$Directory) {
    $flags = if ($Variant -eq 'development') {
        $arcGuard = if ($DisableArcGuard) { '--no-arc-guard' } else { '--arc-guard' }
        @('-g', $arcGuard, '--check-leaks', '--strict-runtime')
    } else { @('--publish') }
    $exe = if ($Variant -eq 'development') { 'agent-debug.exe' } else { 'agent.exe' }
    return @($Sources) + @('--stdlib-path', (Join-Path $SdkPath 'stdlib'), '--auto-stdlib', '--package-project', $SdkPath) + $flags + @('-o', (Join-Path $Directory $exe))
}

function Invoke-CapturedProcess {
    param([string]$Executable, [string[]]$Arguments, [string]$WorkingDirectory, [int]$TimeoutSec, [switch]$MeasureProcess)
    $start = [Diagnostics.ProcessStartInfo]::new()
    $start.FileName = $Executable
    $start.WorkingDirectory = $WorkingDirectory
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    $start.StandardErrorEncoding = [Text.UTF8Encoding]::new($false)
    foreach ($argument in $Arguments) { $start.ArgumentList.Add($argument) }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $start
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $result = [ordered]@{ returncode = $null; timedOut = $false; error = $null; stdout = ''; stderr = ''; stdoutComplete = $false; stderrComplete = $false }
    if ($MeasureProcess) {
        $result.processMetrics = [ordered]@{
            wallDurationSeconds = $null
            totalProcessorTimeSeconds = $null; totalProcessorTimeObservation = 'unavailable'
            peakWorkingSetBytes = $null; peakWorkingSetObservation = 'unavailable'
        }
    }
    $started = $false
    $stdout = $stderr = $null
    try {
        $started = $process.Start()
        if (-not $started) { throw "Could not start $Executable" }
        # Drain both pipes immediately. Sequential reads can deadlock when either pipe fills.
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if ($MeasureProcess) {
            $metrics = $result.processMetrics
            $deadline = $clock.ElapsedMilliseconds + $TimeoutSec * 1000
            $exited = $false
            while ($true) {
                # Some counters disappear at exit. Retain the last successful query and its timing.
                $observation = if ($exited) { 'after-exit' } else { 'during-wait' }
                $process.Refresh()
                try {
                    $cpuTime = $process.TotalProcessorTime
                    if ($cpuTime -is [TimeSpan]) {
                        $metrics.totalProcessorTimeSeconds = $cpuTime.TotalSeconds
                        $metrics.totalProcessorTimeObservation = $observation
                    }
                } catch { }
                try {
                    $peakBytes = $process.PeakWorkingSet64
                    if ($peakBytes -is [long] -and $peakBytes -gt 0) {
                        $metrics.peakWorkingSetBytes = $peakBytes
                        $metrics.peakWorkingSetObservation = $observation
                    }
                } catch { }
                if ($exited) { break }
                $waitMs = [int][Math]::Clamp($deadline - $clock.ElapsedMilliseconds, 0L, 50L)
                $exited = $process.WaitForExit($waitMs)
                if ($exited) { $metrics.wallDurationSeconds = $clock.Elapsed.TotalSeconds }
                elseif ($waitMs -eq 0) { break }
            }
        } else {
            $exited = $process.WaitForExit($TimeoutSec * 1000)
        }
        if (-not $exited) {
            $result.timedOut = $true
            $result.error = "Timeout after ${TimeoutSec}s"
        }
    } catch {
        $result.error = $_.Exception.Message
    } finally {
        if ($started) {
            try {
                if (-not $process.HasExited) {
                    $process.Kill($true)
                    if (-not $process.WaitForExit(10000)) { throw 'Process tree did not exit after termination.' }
                }
                if ($MeasureProcess -and $null -eq $result.processMetrics.wallDurationSeconds) {
                    $result.processMetrics.wallDurationSeconds = $clock.Elapsed.TotalSeconds
                }
                $result.returncode = $process.ExitCode
            } catch { $result.error = (@($result.error, $_.Exception.Message) | Where-Object { $_ }) -join '; ' }
        }
        if ($null -ne $stdout -and $null -ne $stderr) {
            try {
                $drained = [Threading.Tasks.Task]::WhenAll([Threading.Tasks.Task[]]@($stdout, $stderr)).Wait(10000)
                if (-not $drained) { throw 'Timed out draining stdout/stderr.' }
                $result.stdout = $stdout.GetAwaiter().GetResult()
                $result.stderr = $stderr.GetAwaiter().GetResult()
                $result.stdoutComplete = $result.stderrComplete = $true
            } catch { $result.error = (@($result.error, $_.Exception.Message) | Where-Object { $_ }) -join '; ' }
        }
        $clock.Stop()
        $result.durationSeconds = $clock.Elapsed.TotalSeconds
        $result.stdoutBytes = [Text.Encoding]::UTF8.GetByteCount($result.stdout)
        $result.stderrBytes = [Text.Encoding]::UTF8.GetByteCount($result.stderr)
        $result.memoryLeakDetected = ($result.stdout + "`n" + $result.stderr).IndexOf('memory leak detected', [StringComparison]::OrdinalIgnoreCase) -ge 0
        $process.Dispose()
    }
    return [pscustomobject]$result
}

function Invoke-Logged {
    param([string]$Name, [string]$Executable, [string[]]$Arguments, [int]$TimeoutSec = 600,
        [string]$LogName = $Name, [string]$Phase = 'verification', [switch]$RequireOutput,
        [switch]$MeasureProcess)
    $log = Assert-OwnedFile "logs/$LogName.log"
    $record = [ordered]@{ name = $Name; phase = $Phase; argv = @($Executable) + $Arguments; cwd = $ProjectRoot; log = $log; timeoutSeconds = $TimeoutSec; startedUtc = [DateTime]::UtcNow.ToString('o'); status = 'running' }
    if ($Phase -eq 'build') {
        $record.compilerArgv = $record.argv
        $record.gate = $Manifest.scopes.build.gate
    }
    $Manifest.commands.Add($record)
    Save-Manifest
    if ($Phase -ne 'format') { Write-Host "[$Name] running; log=$log" }
    $result = Invoke-CapturedProcess -Executable $Executable -Arguments $Arguments -WorkingDirectory $ProjectRoot -TimeoutSec $TimeoutSec -MeasureProcess:$MeasureProcess
    if ($MeasureProcess) { $record.processMetrics = $result.processMetrics }
    foreach ($key in @('returncode', 'durationSeconds', 'timedOut', 'error', 'stdoutBytes', 'stderrBytes', 'stdoutComplete', 'stderrComplete', 'memoryLeakDetected')) { $record[$key] = $result.$key }
    $failed = $result.error -or $result.returncode -ne 0 -or $result.memoryLeakDetected -or
        ($RequireOutput -and $result.stdoutBytes + $result.stderrBytes -eq 0)
    $record.status = if ($failed) { 'failed' } else { 'passed' }
    $text = "argv=$(ConvertTo-Json -Compress -InputObject $record.argv)`ncwd=$ProjectRoot`nreturncode=$($record.returncode)`ndurationSeconds=$($record.durationSeconds)`ntimeout=$($record.timedOut)`nstdoutBytes=$($record.stdoutBytes)`nstderrBytes=$($record.stderrBytes)`nstdoutComplete=$($record.stdoutComplete)`nstderrComplete=$($record.stderrComplete)`n--- stdout ---`n$($result.stdout)`n--- stderr ---`n$($result.stderr)`nerror=$($record.error)`nmemoryLeakDetected=$($record.memoryLeakDetected)`n`n"
    [IO.File]::AppendAllText($log, $text, $Utf8)
    Assert-File $log
    Save-Manifest
    if ($failed) { throw "$Name failed (exit=$($result.returncode), timeout=$($result.timedOut), ARC leak=$($result.memoryLeakDetected)): $($result.error); log=$log" }
    return $result
}

function Invoke-GatedBuild([string[]]$Sources, [string]$CompilerPath) {
    $scope = $Manifest.scopes.build
    $gate = $Manifest.tools.gate.path
    $scope.gate = [ordered]@{ path = $gate; name = 'build'; timeoutSeconds = 1800; invocation = 'Script' }
    $scope.status = 'running'
    Save-Manifest
    Write-Host '[build] waiting for the shared SDK gate'
    & $gate -Name 'build' -TimeoutSec 1800 -Script {
        # Shared SDK users can rebuild zanc before or after this section.
        $compiler = Get-Identity $CompilerPath
        $Manifest.tools.compiler = $compiler
        foreach ($variant in @('development', 'release')) {
            $arguments = Get-CompilerArguments $Sources $Sdk $variant $RunOutput
            $null = Invoke-Logged "build-$variant" $compiler.path $arguments -TimeoutSec 900 -Phase 'build' -RequireOutput
        }
        if ((Get-Identity $CompilerPath).sha256 -cne $compiler.sha256) { throw 'Tool changed during execution: compiler' }
        $scope.compilerVerified = $true
    }
    if ($LASTEXITCODE -ne 0 -or -not $scope.Contains('compilerVerified')) { throw "Shared SDK build failed (exit=$LASTEXITCODE). See the gate output and build logs." }
    $scope.status = 'passed'
}

function Read-CurrentBuild($SourceHashes, $Tools) {
    $path = Join-Path $Current 'runner.json'
    $previous = Read-Object $path
    if ($previous['schemaVersion'] -ne 2 -or -not (Test-SamePath $previous['output'] $Current) -or
        $previous['buildIdentity'] -isnot [Collections.IDictionary]) {
        throw 'build/current has no native build identity; run without -SkipBuild.'
    }
    $identity = $previous['buildIdentity']
    if (-not $identity.Contains('runnerSha256') -or $identity['runnerSha256'] -cne (Get-Identity $PSCommandPath).sha256) {
        throw 'Native runner identity is missing or differs from current; run without -SkipBuild.'
    }
    if ([bool]$identity['disableArcGuard'] -ne [bool]$DisableArcGuard) {
        throw 'ARC Guard setting differs from the recorded build; run without -SkipBuild.'
    }
    Assert-Hashes $identity['sourceSha256'] $SourceHashes 'Source'
    if ($identity['tools'] -isnot [Collections.IDictionary]) { throw 'Current tool identity is missing; run without -SkipBuild.' }
    foreach ($key in $Tools.Keys) {
        $recorded = $identity['tools'][$key]
        if ($recorded -isnot [Collections.IDictionary] -or $recorded['sha256'] -cne $Tools[$key].sha256 -or
            -not (Test-SamePath $recorded['path'] $Tools[$key].path)) {
            throw "Tool differs from current: $key; run without -SkipBuild."
        }
    }
    foreach ($variant in @('development', 'release')) {
        $name = if ($variant -eq 'development') { 'agent-debug.exe' } else { 'agent.exe' }
        $expected = Join-Path $Current $name
        $recorded = $identity['executables'][$variant]
        if (-not (Test-SamePath $recorded['path'] $expected) -or (Get-Identity $expected).sha256 -cne $recorded['sha256']) {
            throw "Executable differs from current: $expected; run without -SkipBuild."
        }
    }
    foreach ($name in @('format', 'check-format', 'build-development', 'build-release')) {
        $expected = Join-Path $Current "logs/$name.log"
        if ((Get-Identity $expected).sha256 -cne $identity['logSha256'][$name]) {
            throw "Build evidence differs from current: $expected; run without -SkipBuild."
        }
    }
    return @{ identity = $identity; manifest = (Get-Identity $path) }
}

function Invoke-IndependentChecks([int]$Protocol) {
    $scope = $Manifest.scopes.independentVerification
    $scope.status = 'running'
    $python = Get-Command python, python3 -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $python) { throw '-IndependentVerify requires Python 3.11+; native development does not require Python.' }
    $python = $python.Source
    $probe = 'import importlib.util,json,shutil,sys; assert sys.version_info >= (3,11), "Python 3.11+ required"; print(json.dumps({"executable":sys.executable,"version":sys.version,"ruffExecutable":shutil.which("ruff"),"ruffModule":importlib.util.find_spec("ruff") is not None}))'
    $info = (Invoke-Logged 'python-tooling' $python @('-I', '-B', '-c', $probe) -RequireOutput).stdout | ConvertFrom-Json -AsHashtable
    $Manifest.python = $info
    $Manifest.tools.python = Get-Identity $info['executable']
    [string[]]$files = @(Get-ChildItem -LiteralPath (Join-Path $ProjectRoot 'scripts'), (Join-Path $ProjectRoot 'tests') -Recurse -File -Filter '*.py' | ForEach-Object FullName)
    [Array]::Sort($files, [StringComparer]::OrdinalIgnoreCase)
    $scope.pythonChecks = 'running'
    if ($info['ruffExecutable'] -or $info['ruffModule']) {
        $ruffExe = if ($info['ruffExecutable']) { $info['ruffExecutable'] } else { $python }
        $ruffPrefix = if ($info['ruffExecutable']) { @() } else { @('-I', '-B', '-m', 'ruff') }
        $Manifest.pythonCheck = 'ruff format --check and ruff check'
        if ($info['ruffExecutable']) { $Manifest.tools.ruff = Get-Identity $ruffExe }
        $null = Invoke-Logged 'python-format' $ruffExe ($ruffPrefix + @('format', '--check', '--no-cache') + $files)
        $null = Invoke-Logged 'python-lint' $ruffExe ($ruffPrefix + @('check', '--no-cache') + $files)
    } else {
        $Manifest.pythonCheck = 'compile syntax only; Ruff unavailable; no formatter/lint result claimed'
        $code = 'import pathlib,sys; [compile(pathlib.Path(p).read_bytes(),p,"exec") for p in sys.argv[1:]]; print(f"Python syntax: {len(sys.argv)-1} files passed")'
        $null = Invoke-Logged 'python-syntax' $python (@('-I', '-B', '-c', $code) + $files) -RequireOutput
    }
    $scope.pythonChecks = 'passed'
    $scope.architecture = 'running'
    $null = Invoke-Logged 'architecture' $python @('-I', '-B', (Join-Path $ProjectRoot 'tests/test_architecture.py')) -RequireOutput
    $scope.architecture = 'passed'
    $configPath = Join-Path $RunOutput 'config.json'
    $testFile = if ($ListLearning -and $Protocol -eq 2) { 'tests/test_list_learning_active.py' }
    elseif ($ListLearning) { 'tests/test_list_learning.py' }
    elseif ($RequirementScale) { 'tests/test_requirement_scale.py' }
    elseif ($RequirementMethodLearning) { 'tests/test_requirement_methods.py' }
    elseif ($RequirementInduction) { 'tests/test_requirement_induction.py' }
    elseif ($RequirementLearning) { 'tests/test_requirement_learning.py' }
    elseif ($ProgramLearning) { 'tests/test_program_learning.py' }
    elseif ($KnowledgeRevision) { 'tests/test_knowledge_revision.py' }
    elseif ($ActiveSampling) { 'tests/test_active_sampling.py' }
    else { 'tests/test_results.py' }
    foreach ($variant in @('release', 'development')) {
        if ($variant -eq 'development' -and -not $DebugVerify) { continue }
        $scope[$variant] = 'running'
        $testArguments = @('-I', '-B', (Join-Path $ProjectRoot $testFile), '--artifacts', $RunOutput, '--config', $configPath, '--exe', $Manifest.executables[$variant].path)
        if ($ListLearning) { $testArguments += @('--sdk', $Sdk) }
        if (-not $specializedExperiment) { $testArguments += 'ArtifactTests' }
        $null = Invoke-Logged "verify-$variant" $python $testArguments -TimeoutSec 3600 -RequireOutput
        $scope[$variant] = 'passed'
    }
    if ($Reference) {
        $Manifest.scopes.reference.status = 'running'
        $null = Invoke-Logged 'verify-reference' $python @('-I', '-B', (Join-Path $ProjectRoot 'tests/test_results.py'), '--artifacts', $RunOutput, '--config', $configPath, '--exe', $Manifest.executables.release.path, '--reference', $Reference, 'ReferenceTests') -TimeoutSec 3600 -RequireOutput
        $Manifest.scopes.reference.status = 'passed'
    }
    if (-not $specializedExperiment -and $Protocol -in 3, 4, 5) {
        $scope.analysis = 'running'
        $null = Invoke-Logged 'analysis' $python @('-I', '-B', (Join-Path $ProjectRoot 'scripts/analyze.py'), '--artifacts', $RunOutput, '--config', $configPath) -RequireOutput
        $null = Read-Object (Join-Path $RunOutput 'diagnostics.json')
        $scope.analysis = 'passed'
    } else { $scope.analysis = 'not-applicable' }
    $scope.status = 'passed'
}

$mutex = $null
$locked = $false
$clock = [Diagnostics.Stopwatch]::StartNew()
$exitCode = 1
try {
    if ($BuildOnly -and $SelftestOnly) { throw '-BuildOnly and -SelftestOnly are mutually exclusive.' }
    $selectedModes = @(@($ActiveSampling, $KnowledgeRevision, $ProgramLearning, $RequirementLearning, $RequirementInduction, $RequirementMethodLearning, $ListLearning, $RequirementScale) | Where-Object { [bool]$_ })
    if ($selectedModes.Count -gt 1) { throw '-ActiveSampling, -KnowledgeRevision, -ProgramLearning, -RequirementLearning, -RequirementInduction, -RequirementMethodLearning, -ListLearning and -RequirementScale are mutually exclusive.' }
    $specializedExperiment = $selectedModes.Count -eq 1
    if ($specializedExperiment -and -not $Experiment) { throw '-ActiveSampling, -KnowledgeRevision, -ProgramLearning, -RequirementLearning, -RequirementInduction, -RequirementMethodLearning, -ListLearning and -RequirementScale require -Experiment and a named -Output.' }
    if ($specializedExperiment -and $Reference) { throw '-Reference comparison is supported only for legacy experiments.' }
    if ($Experiment -and ($BuildOnly -or $SelftestOnly)) { throw '-Experiment always runs the full experiment; do not combine it with -BuildOnly or -SelftestOnly.' }
    if ($DebugVerify -or $Reference) { $IndependentVerify = $true }
    if ($IndependentVerify -and -not $Experiment) { throw '-IndependentVerify, -DebugVerify and -Reference require -Experiment and a named -Output build/runs/<name>.' }
    if ($Experiment -and -not $Output) { throw '-Experiment requires an explicit -Output build/runs/<name>; no timestamp directory is created.' }
    if ($Output -and -not $Experiment) { throw '-Output is for explicit research; daily output is build/current.' }
    $Sdk = Get-FullPath $Sdk
    if ($ProgramLearning -and -not $PSBoundParameters.ContainsKey('Config')) { $Config = Join-Path $ProjectRoot 'config/program-learning.json' }
    if ($RequirementLearning -and -not $PSBoundParameters.ContainsKey('Config')) { $Config = Join-Path $ProjectRoot 'config/requirement-learning.json' }
    if ($RequirementInduction -and -not $PSBoundParameters.ContainsKey('Config')) { $Config = Join-Path $ProjectRoot 'config/requirement-induction.json' }
    if ($RequirementMethodLearning -and -not $PSBoundParameters.ContainsKey('Config')) { $Config = Join-Path $ProjectRoot 'config/requirement-method-learning.json' }
    if ($ListLearning -and -not $PSBoundParameters.ContainsKey('Config')) { $Config = Join-Path $ProjectRoot 'config/list-learning.json' }
    if ($RequirementScale -and -not $PSBoundParameters.ContainsKey('Config')) { $Config = Join-Path $ProjectRoot 'config/requirement-scale.json' }
    $Config = Get-FullPath $Config
    $separateSelftestConfig = $ProgramLearning -or $RequirementLearning -or $RequirementInduction -or $RequirementMethodLearning -or $ListLearning -or $RequirementScale
    $selftestConfig = if ($separateSelftestConfig) { Join-Path $ProjectRoot 'config/feature-expansion-a.json' } else { $Config }
    $RunOutput = if ($Experiment) { Get-FullPath $Output } else { $Current }
    Assert-OutputPath $RunOutput ([bool]$Experiment)
    if ($Experiment -and (Test-Path -LiteralPath $RunOutput)) { throw "Research output already exists: $RunOutput" }
    if ($Reference) {
        $Reference = Get-FullPath $Reference
        Assert-PlainPath $Reference
        if (-not [IO.Directory]::Exists($Reference)) { throw '-Reference must name an existing unpacked archive directory.' }
        $separator = [IO.Path]::DirectorySeparatorChar
        if ((Test-SamePath $Reference $RunOutput) -or $RunOutput.StartsWith($Reference.TrimEnd($separator) + $separator, [StringComparison]::OrdinalIgnoreCase) -or
            $Reference.StartsWith($RunOutput + $separator, [StringComparison]::OrdinalIgnoreCase)) { throw 'Research output and read-only reference must not overlap.' }
        $null = Read-Object (Join-Path $Reference 'results.json')
    }
    # Serialize this project's current output and source formatting; SDK compilation also
    # takes its own shared gate below. No persistent local lock or payload files are needed.
    $mutex = [Threading.Mutex]::new($false, ('Local\ZanAgent_' + ($ProjectRoot.ToUpperInvariant() -replace '[^A-Z0-9]', '_')))
    try { $locked = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'Another native runner is using this project; wait for it to finish.' }
    $sources = @(Get-Sources)
    $sourceHashes = Get-SourceHashes $sources
    $configIdentity = Get-Identity $Config
    $configBytes = [IO.File]::ReadAllBytes($Config)
    $configDocument = Read-Object $Config $configBytes
    if ($ActiveSampling -and -not $configDocument.ContainsKey('activeSampling')) { throw '-ActiveSampling requires an activeSampling configuration.' }
    if ($KnowledgeRevision -and -not $configDocument.ContainsKey('knowledgeRevision')) { throw '-KnowledgeRevision requires a knowledgeRevision configuration.' }
    if ($ProgramLearning -and $configDocument['schemaVersion'] -ne 1) { throw '-ProgramLearning requires independent config schemaVersion 1.' }
    if ($RequirementLearning -and $configDocument['schemaVersion'] -ne 1) { throw '-RequirementLearning requires independent config schemaVersion 1.' }
    if ($RequirementInduction -and $configDocument['schemaVersion'] -ne 1) { throw '-RequirementInduction requires independent config schemaVersion 1.' }
    if ($RequirementMethodLearning -and $configDocument['schemaVersion'] -ne 1) { throw '-RequirementMethodLearning requires independent config schemaVersion 1.' }
    $selftestConfigIdentity = if ($separateSelftestConfig) { Get-Identity $selftestConfig } else { $null }
    $protocol = if ($ListLearning) {
        $schemaVersion = $configDocument['schemaVersion']
        if (($schemaVersion -isnot [long] -and $schemaVersion -isnot [double]) -or
            ($schemaVersion -ne 1 -and $schemaVersion -ne 2)) {
            throw '-ListLearning requires independent config schemaVersion 1 or 2.'
        }
        [int]$schemaVersion
    } elseif ($RequirementScale) {
        $schemaVersion = $configDocument['schemaVersion']
        if (($schemaVersion -isnot [long] -and $schemaVersion -isnot [double]) -or $schemaVersion -ne 1) {
            throw '-RequirementScale requires independent config schemaVersion 1.'
        }
        [int]$schemaVersion
    } elseif ($configDocument.ContainsKey('protocolVersion')) { [int]$configDocument['protocolVersion'] } else { 1 }
    if ($ListLearning) {
        $listCheckpoints = [ordered]@{ baseline = 'base-student.json' }
        if ($protocol -eq 2) { $listCheckpoints['fixed'] = 'fixed-student.json' }
        $listCheckpoints['learned'] = 'student.json'
        foreach ($variant in $listCheckpoints.Keys) {
            $KnownFiles += @("benchmark-$variant.json", "logs/benchmark-$variant.log")
        }
    }
    if ($RequirementScale) {
        $capacities = $configDocument['capacities']
        if ($capacities -isnot [array] -or $capacities.Count -eq 0) { throw '-RequirementScale requires a nonempty capacities array.' }
        $indexFiles = [ordered]@{}
        foreach ($capacity in $capacities) {
            if (($capacity -isnot [long] -and $capacity -isnot [double]) -or
                $capacity -lt 1 -or $capacity -gt 250000 -or $capacity -ne [Math]::Truncate($capacity)) {
                throw '-RequirementScale capacities must be integers from 1 to 250000.'
            }
            $key = ([int]$capacity).ToString([Globalization.CultureInfo]::InvariantCulture)
            $indexFiles[$key] = "index-$key.rgi"
        }
        $indexFiles['dense'] = 'index-dense.rgi'
        foreach ($variant in $indexFiles.Keys) {
            $KnownFiles += @($indexFiles[$variant], "index-cold-$variant.json", "logs/index-cold-$variant.log")
        }
        $KnownFiles += 'results.json'
    }
    $compilerPath = Join-Path $Sdk 'build/zanc.exe'
    $tools = [ordered]@{
        compiler = $(if ($SkipBuild) { Get-Identity $compilerPath })
        formatter = (Get-Identity (Join-Path $Sdk 'build/zanfmt.exe'))
        gate = (Get-Identity (Join-Path $Sdk 'scripts/build_gate.ps1'))
        scheduler = (Get-Identity (Join-Path $Sdk 'scripts/sched.ps1'))
        powershell = (Get-Identity (Get-Process -Id $PID).Path)
    }
    $reused = if ($SkipBuild) { Read-CurrentBuild $sourceHashes $tools } else { $null }
    # Preflight every replaceable slot before changing any existing current files.
    foreach ($relative in $KnownFiles) { $null = Assert-OwnedFile $relative }
    $replaced = @()
    if (-not $Experiment) {
        $preserve = if ($SkipBuild) { @('agent-debug.exe', 'agent.exe', 'logs/format.log', 'logs/check-format.log', 'logs/build-development.log', 'logs/build-release.log') } else { @() }
        foreach ($relative in $KnownFiles) {
            $path = Assert-OwnedFile $relative
            if ($relative -notin $preserve -and [IO.File]::Exists($path)) { [IO.File]::Delete($path); $replaced += $relative }
        }
    }
    if ($Experiment) {
        [IO.Directory]::CreateDirectory($Runs) | Out-Null
        if (Test-Path -LiteralPath $RunOutput) { throw "Research output already exists: $RunOutput" }
        New-Item -ItemType Directory -Path $RunOutput -ErrorAction Stop | Out-Null
    }
    [IO.Directory]::CreateDirectory((Join-Path $RunOutput 'logs')) | Out-Null
    $scriptHashes = [ordered]@{}
    $scriptPaths = @($PSCommandPath) + @(Get-ChildItem -LiteralPath (Join-Path $ProjectRoot 'scripts'), (Join-Path $ProjectRoot 'tests') -Recurse -File -Filter '*.py' | ForEach-Object FullName)
    if ($ListLearning) { $scriptPaths += Join-Path $ProjectRoot 'tests/verify_list_zan.ps1' }
    foreach ($path in $scriptPaths) {
        $scriptHashes[[IO.Path]::GetRelativePath($ProjectRoot, $path).Replace('\', '/')] = (Get-Identity $path).sha256
    }
    $Manifest = [ordered]@{
        schemaVersion = 2; status = 'running'; scope = $(if ($Experiment) { 'experiment' } elseif ($BuildOnly) { 'build-only' } else { 'native-selftests' })
        startedUtc = [DateTime]::UtcNow.ToString('o'); project = $ProjectRoot; output = $RunOutput; sdk = $Sdk
        platform = [Environment]::OSVersion.ToString(); powershellVersion = $PSVersionTable.PSVersion.ToString()
        config = $configIdentity; sourceSha256BeforeFormat = $sourceHashes; sourceSha256 = $sourceHashes; scriptSha256 = $scriptHashes; tools = $tools
        skipBuild = [bool]$SkipBuild; activeSampling = [bool]$ActiveSampling; knowledgeRevision = [bool]$KnowledgeRevision; programLearning = [bool]$ProgramLearning
        requirementLearning = [bool]$RequirementLearning; requirementInduction = [bool]$RequirementInduction; requirementMethodLearning = [bool]$RequirementMethodLearning
        listLearning = [bool]$ListLearning; requirementScale = [bool]$RequirementScale
        debugVerify = [bool]$DebugVerify; replacedKnownFiles = $replaced; reference = $Reference
        commands = [Collections.Generic.List[object]]::new(); executables = [ordered]@{}; buildIdentity = $null
        durationUnit = 'seconds'; peakMemoryBytes = $null; peakMemoryMethod = 'not measured'
        scopes = [ordered]@{
            format = [ordered]@{ status = 'not-run' }; build = [ordered]@{ status = 'not-run' }
            selftests = [ordered]@{ development = 'not-run'; release = 'not-run' }
            experiment = [ordered]@{ status = $(if ($Experiment) { 'not-run' } else { 'not-requested' }) }
            independentVerification = [ordered]@{ status = $(if ($IndependentVerify) { 'not-run' } else { 'not-requested' }); architecture = 'not-run'; pythonChecks = 'not-run'; release = 'not-run'; development = $(if ($DebugVerify) { 'not-run' } else { 'not-requested' }); analysis = 'not-run' }
            reference = [ordered]@{ status = $(if ($Reference) { 'not-run' } else { 'not-requested' }) }
        }
    }
    if ($separateSelftestConfig) { $Manifest.selftestConfig = $selftestConfigIdentity }
    if ($ListLearning -or $RequirementScale) {
        $benchmarkVariants = if ($ListLearning) { $listCheckpoints.Keys } else { $indexFiles.Keys }
        $Manifest.scopes.benchmarks = [ordered]@{ status = 'not-run' }
        foreach ($variant in $benchmarkVariants) { $Manifest.scopes.benchmarks[$variant] = 'not-run' }
        $Manifest.benchmarks = [ordered]@{}
    }
    $configPath = Assert-OwnedFile 'config.json'
    [IO.File]::WriteAllBytes($configPath, $configBytes)
    $Manifest.config.snapshotPath = $configPath
    $Manifest.config.snapshotSha256 = (Get-Identity $configPath).sha256
    if ($Manifest.config.snapshotSha256 -cne $configIdentity.sha256) { throw 'Config changed while being snapshotted.' }
    Save-Manifest
    if ($SkipBuild) {
        $Manifest.buildIdentity = $reused.identity
        $Manifest.reusedFromManifest = $reused.manifest
        if ($Experiment) {
            foreach ($name in @('agent-debug.exe', 'agent.exe')) { [IO.File]::Copy((Join-Path $Current $name), (Assert-OwnedFile $name), $false) }
        }
        $Manifest.scopes.build.status = 'reused'
        $Manifest.scopes.format.status = 'reused'
    } else {
        $Manifest.scopes.format.status = 'running'
        Write-Host "Formatting and checking $($sources.Count) sources; logs=$RunOutput/logs/{format,check-format}.log"
        foreach ($source in $sources) {
            $key = [IO.Path]::GetRelativePath($ProjectRoot, $source).Replace('\', '/')
            $null = Invoke-Logged "format:$key" $tools.formatter.path @($source) -LogName 'format' -Phase 'format' -TimeoutSec 120
            $null = Invoke-Logged "check-format:$key" $tools.formatter.path @('--check', $source) -LogName 'check-format' -Phase 'format' -TimeoutSec 120
        }
        $Manifest.scopes.format.status = 'passed'
        $Manifest.sourceSha256 = Get-SourceHashes $sources
        Invoke-GatedBuild $sources $compilerPath
    }
    foreach ($variant in @('development', 'release')) {
        $name = if ($variant -eq 'development') { 'agent-debug.exe' } else { 'agent.exe' }
        $Manifest.executables[$variant] = Get-Identity (Assert-OwnedFile $name)
        if ($SkipBuild -and $Manifest.executables[$variant].sha256 -cne $reused.identity['executables'][$variant]['sha256']) { throw "Reused $variant executable changed during copying." }
    }
    if (-not $SkipBuild) {
        $buildLogs = [ordered]@{}
        foreach ($name in @('format', 'check-format', 'build-development', 'build-release')) { $buildLogs[$name] = (Get-Identity (Join-Path $RunOutput "logs/$name.log")).sha256 }
        $Manifest.buildIdentity = [ordered]@{ completedUtc = [DateTime]::UtcNow.ToString('o'); runnerSha256 = (Get-Identity $PSCommandPath).sha256; disableArcGuard = [bool]$DisableArcGuard; sourceSha256 = $Manifest.sourceSha256; tools = $tools; executables = $Manifest.executables; commands = @($Manifest.commands | Where-Object phase -in @('format', 'build')); logSha256 = $buildLogs }
    }
    Save-Manifest
    if (-not $BuildOnly) {
        foreach ($variant in @('development', 'release')) {
            $Manifest.scopes.selftests[$variant] = 'running'
            $reportPath = Assert-OwnedFile "selftest-$variant.json"
            $nativeSelftestConfig = if ($separateSelftestConfig) { $selftestConfig } else { $configPath }
            $null = Invoke-Logged "selftest-$variant" $Manifest.executables[$variant].path @('selftest', $nativeSelftestConfig, $reportPath) -RequireOutput
            $report = Read-Object $reportPath
            if ($report['schemaVersion'] -ne 1 -or $report['passed'] -isnot [bool] -or -not $report['passed']) { throw "Selftest did not report passed=true: $reportPath" }
            $Manifest.scopes.selftests[$variant] = 'passed'
        }
        if ($Experiment) {
            $Manifest.scopes.experiment.status = 'running'
            $experimentCommand = if ($ListLearning) { 'list-learning' }
            elseif ($RequirementScale) { 'requirement-scale' }
            elseif ($RequirementMethodLearning) { 'requirement-method-learning' }
            elseif ($RequirementInduction) { 'requirement-induction' }
            elseif ($RequirementLearning) { 'requirement-learning' }
            elseif ($ProgramLearning) { 'program-learning' }
            elseif ($KnowledgeRevision) { 'knowledge-revision' }
            elseif ($ActiveSampling) { 'active-sampling' }
            else { 'experiment' }
            $null = Invoke-Logged 'experiment-release' $Manifest.executables.release.path @($experimentCommand, $configPath, $RunOutput) -TimeoutSec 3600 -RequireOutput -MeasureProcess:$RequirementScale
            $null = Read-Object (Join-Path $RunOutput 'results.json')
            $Manifest.scopes.experiment.status = 'passed'
            if ($ListLearning) {
                $benchmarkScope = $Manifest.scopes.benchmarks
                $benchmarkScope.status = 'running'
                foreach ($variant in $listCheckpoints.Keys) {
                    $benchmarkScope[$variant] = 'running'
                    $checkpoint = Join-Path $RunOutput $listCheckpoints[$variant]
                    $name = "benchmark-$variant"
                    $reportPath = Assert-OwnedFile "$name.json"
                    $benchmark = [ordered]@{ command = $name; checkpoint = (Get-Identity $checkpoint); report = $null }
                    $Manifest.benchmarks[$variant] = $benchmark
                    $null = Invoke-Logged $name $Manifest.executables.release.path @('list-benchmark', $checkpoint, $configPath, $reportPath) -Phase 'benchmark' -MeasureProcess
                    $null = Read-Object $reportPath
                    $benchmark.report = Get-Identity $reportPath
                    $benchmarkScope[$variant] = 'passed'
                }
                $benchmarkScope.status = 'passed'
                Save-Manifest
            } elseif ($RequirementScale) {
                $benchmarkScope = $Manifest.scopes.benchmarks
                $benchmarkScope.status = 'running'
                foreach ($variant in $indexFiles.Keys) {
                    $benchmarkScope[$variant] = 'running'
                    $indexPath = Join-Path $RunOutput $indexFiles[$variant]
                    $name = "index-cold-$variant"
                    $reportPath = Assert-OwnedFile "$name.json"
                    $benchmark = [ordered]@{ command = $name; index = (Get-Identity $indexPath); report = $null }
                    $Manifest.benchmarks[$variant] = $benchmark
                    $null = Invoke-Logged $name $Manifest.executables.release.path @('requirement-index-benchmark', $indexPath, $reportPath) -Phase 'benchmark' -RequireOutput -MeasureProcess
                    $null = Read-Object $reportPath
                    $benchmark.report = Get-Identity $reportPath
                    $benchmarkScope[$variant] = 'passed'
                }
                $benchmarkScope.status = 'passed'
                Save-Manifest
            }
            if ($IndependentVerify) { Invoke-IndependentChecks $protocol }
        }
    }
    if ((Get-Identity $configPath).sha256 -cne $Manifest.config.snapshotSha256) { throw 'Config snapshot changed during execution.' }
    if ($separateSelftestConfig -and (Get-Identity $selftestConfig).sha256 -cne $Manifest.selftestConfig.sha256) { throw 'Selftest config changed during execution.' }
    Assert-Hashes $Manifest.sourceSha256 (Get-SourceHashes @(Get-Sources)) 'Source changed during execution'
    $toolsToRecheck = @('formatter', 'gate', 'scheduler', 'powershell')
    if ($SkipBuild) { $toolsToRecheck += 'compiler' }
    foreach ($key in $toolsToRecheck) {
        if ((Get-Identity $tools[$key].path).sha256 -cne $tools[$key].sha256) { throw "Tool changed during execution: $key" }
    }
    foreach ($variant in @('development', 'release')) {
        if ((Get-Identity $Manifest.executables[$variant].path).sha256 -cne $Manifest.executables[$variant].sha256) { throw "Executable changed during execution: $variant" }
    }
    $Manifest.status = if ($BuildOnly) { 'built' } else { 'passed' }
    $exitCode = 0
} catch {
    if ($null -ne $Manifest) {
        $Manifest.status = 'failed'
        $Manifest.error = $_.Exception.Message
        foreach ($scope in $Manifest.scopes.Values) {
            foreach ($key in @($scope.Keys)) { if ($scope[$key] -eq 'running') { $scope[$key] = 'failed' } }
        }
    }
    [Console]::Error.WriteLine('ERROR: ' + $_.Exception.Message)
} finally {
    $clock.Stop()
    if ($null -ne $Manifest) {
        $Manifest.finishedUtc = [DateTime]::UtcNow.ToString('o')
        $Manifest.durationSeconds = $clock.Elapsed.TotalSeconds
        try { Save-Manifest } catch { [Console]::Error.WriteLine('ERROR writing runner.json: ' + $_.Exception.Message); $exitCode = 1 }
    }
    if ($locked) { $mutex.ReleaseMutex() }
    if ($null -ne $mutex) { $mutex.Dispose() }
}
if ($null -ne $Manifest) { Write-Host "Runner $($Manifest.status); scope=$($Manifest.scope); report=$RunOutput/runner.json" }
exit $exitCode
