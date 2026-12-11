# Install AI Council into the agents on this Windows machine - the loader for Windows (HK-D16);
# Linux and macOS have install-hooks.sh. It downloads the hooks archive, picks this machine's build
# of the hook program by the table the archive carries, and runs `council-hooks.exe install`, which
# does everything else: asks the Council about the key, finds the agents, puts itself in place,
# writes Council's tree and every agent's settings, and reports. Idempotent - safe to run again.
#
# Run it as Profile > API Keys hands it out, in Windows PowerShell 5.1 or PowerShell 7:
#   $env:AI_COUNCIL_API_TOKEN='aic_...'; $env:AI_COUNCIL_URL='https://council.example.com'
#   irm https://council.example.com/install-hooks.ps1 | iex
# The execution policy does not stop a script piped into iex (measured under Restricted, 2026-11-26).
#
# Under iex this text runs in the person's own session: it never calls `exit` (that would close
# their window) and leaves no variable behind - the work is one script block, and its outcome is
# $LASTEXITCODE. Windows runs a program only by a name that ends in .exe, so every build is run
# under its own name. Taking Council out: `council-hooks.exe install --uninstall`, from
# %USERPROFILE%\.claude\hooks\ai-council-bin.
& {
    $ErrorActionPreference = 'Stop'
    # Windows PowerShell 5.1 draws a progress bar per received block and downloads many times slower.
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = `
        [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    function Say-Refused([string]$why, [string[]]$more) {
        Write-Host "ERROR: the AI Council hook program cannot run on this machine: $why" -ForegroundColor Red
        foreach ($line in $more) { Write-Host "       $line" -ForegroundColor Red }
        Write-Host "       Nothing was installed or changed: every Council hook runs on this program (HK-D8)." -ForegroundColor Red
    }

    # A native program's exit code and what it printed; a program that does not start is 127.
    # Its stderr is read with the error preference lowered: 5.1 turns redirected stderr into errors.
    function Invoke-Native([string]$file, [string[]]$arguments) {
        $saved = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $text = (& $file @arguments 2>&1 | ForEach-Object { "$_" }) -join "`n"
            return @{ Code = $LASTEXITCODE; Text = $text }
        } catch {
            return @{ Code = 127; Text = $_.Exception.Message }
        } finally {
            $ErrorActionPreference = $saved
        }
    }

    # GLOBS is the table's comma list of patterns; -like matches them as the shell loader's `case` does.
    function Test-Globs([string]$globs, [string]$value) {
        foreach ($glob in $globs.Split(',')) {
            if ($value -like $glob) { return $true }
        }
        return $false
    }

    $base = "$env:AI_COUNCIL_URL".TrimEnd('/')
    if (-not $base) {
        Write-Host "ERROR: the install requires AI_COUNCIL_URL (the Council base URL). Example:" -ForegroundColor Red
        Write-Host "         `$env:AI_COUNCIL_API_TOKEN='aic_...'; `$env:AI_COUNCIL_URL='https://council.example.com'" -ForegroundColor Red
        Write-Host "         irm https://council.example.com/install-hooks.ps1 | iex" -ForegroundColor Red
        $global:LASTEXITCODE = 1
        return
    }
    $tar = Join-Path $env:SystemRoot 'System32\tar.exe'
    if (-not (Test-Path -LiteralPath $tar)) {
        Write-Host "ERROR: $tar is missing; it comes with Windows 10 1803 and newer." -ForegroundColor Red
        $global:LASTEXITCODE = 1
        return
    }

    $work = Join-Path ([IO.Path]::GetTempPath()) ('ai-council-install-' + [guid]::NewGuid().ToString('N'))
    $savedRoot = $env:AI_COUNCIL_HOOKS_ROOT
    New-Item -ItemType Directory -Path $work | Out-Null
    try {
        $archive = Join-Path $work 'ai-council-hooks.tar.gz'
        $url = "$base/agent/ai-council-hooks.tar.gz"
        Write-Host "[..] Downloading hooks from $url"
        try {
            Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing -TimeoutSec 120
        } catch {
            Write-Host "ERROR: failed to download ${url}: $($_.Exception.Message)" -ForegroundColor Red
            Write-Host "       Check that AI_COUNCIL_URL points at a reachable Council serving /agent/." -ForegroundColor Red
            $global:LASTEXITCODE = 1
            return
        }
        $null = Invoke-Native $tar @('-xzf', $archive, '-C', $work, 'ai-council-builds')
        $builds = Join-Path $work 'ai-council-builds'
        $table = Join-Path $builds 'platforms.txt'
        if (-not (Test-Path -LiteralPath $table)) {
            Say-Refused "this Council's hooks archive carries no build of it (an older Council)" @()
            $global:LASTEXITCODE = 1
            return
        }

        # What the shell loader asks `uname`: the system is Windows_NT, the machine the processor
        # this Windows runs on (the 64-bit one when this shell is a 32-bit process).
        $sysname = 'Windows_NT'
        $machine = if ($env:PROCESSOR_ARCHITEW6432) { $env:PROCESSOR_ARCHITEW6432 } else { $env:PROCESSOR_ARCHITECTURE }
        $named = @()
        $tried = @()
        foreach ($line in Get-Content -LiteralPath $table) {
            $row = $line.Trim()
            if (-not $row -or $row.StartsWith('#')) { continue }
            $columns = $row -split '\s+'
            if ($columns.Count -lt 4) { continue }
            $named += $columns[0]
            if ((Test-Globs $columns[2] $sysname) -and (Test-Globs $columns[3] $machine)) {
                $tried += $columns[0]
            }
        }
        if ($tried.Count -eq 0) {
            Say-Refused "there is no build for this platform ($sysname $machine)" @("Builds exist for: $($named -join ' ').")
            $global:LASTEXITCODE = 1
            return
        }

        # Of the platforms the table names here, in its order, the first build that answers `version`.
        $build = $null
        $platform = $null
        $reasons = @()
        foreach ($candidate in $tried) {
            $found = Get-ChildItem -LiteralPath (Join-Path $builds $candidate) -Filter 'council-hooks*.exe' -File -ErrorAction SilentlyContinue |
                Select-Object -First 1
            if (-not $found) {
                $reasons += "the archive names $candidate and carries no build of it"
                continue
            }
            $answer = Invoke-Native $found.FullName @('version')
            if ($answer.Code -eq 0) {
                $build = $found.FullName
                $platform = $candidate
                break
            }
            $reasons += "the $candidate build failed to answer 'version' (exit $($answer.Code)): $($answer.Text)"
        }
        if (-not $build) {
            Say-Refused ($reasons -join '; ') @()
            $global:LASTEXITCODE = 1
            return
        }
        if ($reasons.Count -gt 0) {
            Write-Host "[..] $($reasons -join '; ') - the $platform build answers, installing it"
        }

        $env:AI_COUNCIL_HOOKS_ROOT = Join-Path $env:USERPROFILE '.claude\hooks'
        & $build install --archive $archive --from $base --program $platform
        $rc = $LASTEXITCODE
        $global:LASTEXITCODE = $rc
    } finally {
        $env:AI_COUNCIL_HOOKS_ROOT = $savedRoot
        Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
    }
}
