# build | deploy | test | compose <arguments>, for the .bat files in this repository.
# Without a param block, so that options such as "-f" reach Docker Compose unchanged.
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'deployment-common.ps1')
Set-Location -LiteralPath $script:RepoRoot

$action = "$($args[0])".ToLowerInvariant()
$rest = [string[]]@($args | Select-Object -Skip 1)

function Show-RuntimeStatus {
    # Asks inside the container, which knows the API token.
    param([string[]]$Options)
    $code = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime-status.py') -Raw
    $code | & docker @(Get-ComposeCommand @('*') (@('exec', '-T', 'pandocr-web', 'python', '-') + $Options))
    return
}

try {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'docker was not found. Install Docker Desktop and start it.' }
    if ($null -eq (Invoke-Quiet 'docker' @('info', '--format', '{{.ServerVersion}}'))) { throw 'Docker is not running. Start Docker Desktop first.' }

    $requested = if ($action -ne 'compose' -and $rest.Count -gt 0) { $rest[0] } else { '' }
    $baseEnv = Select-EnvFile $requested
    $script:EnvFiles = @($baseEnv, (Initialize-ControllerToken $baseEnv))
    if ($action -ne 'compose') { Write-Ok "Settings: $baseEnv" }
    if ($action -in @('build', 'deploy')) {
        $models = [string[]]@(Get-DeployedModels)
        $services = $script:SupportServices + @(Get-ServicesOfModels $models (Get-Setting 'UNLIMITED_OCR_BACKEND' 'transformers').ToLowerInvariant())
        Write-Ok "Models: $($models -join ', ')"
    }

    switch ($action) {
        'compose' {
            & docker @(Get-ComposeCommand @('*') $rest)
            exit $LASTEXITCODE
        }
        'build' {
            Assert-ComposeVersion
            Update-Images $services
            Write-Ok 'Build complete. Next: deploy.bat'
        }
        'deploy' {
            Assert-ComposeVersion
            Assert-PortsAvailable (@('pandocr-web') + $models)
            Remove-StaleContainers
            Invoke-Checked 'docker' (Get-ComposeCommand @('*') (@('up', '-d', '--no-start', '--force-recreate') + $services)) 'Creating the containers'
            Invoke-Checked 'docker' (Get-ComposeCommand @('*') (@('up', '-d', '--no-recreate', '--no-deps', '--wait', '--wait-timeout', '180') + $script:SupportServices)) 'Starting the WebUI'
            Show-RuntimeStatus
            if ($LASTEXITCODE -ne 0) { throw 'The WebUI is running, but the selected model cannot start. See the message above.' }
            Write-Ok "WebUI: $(Get-WebUrl)"
            Write-Host 'Only the selected model runs. The controller stops it and waits for its GPU memory before it starts another one.'
            Write-Host 'Logs: scripts\compose.bat logs -f pandocr-web    Stop: scripts\compose.bat down'
        }
        'test' {
            $ready = Invoke-WebApi '/readyz'
            if ($ready.Status -ne 200) { throw "The WebUI does not answer at $(Get-WebUrl) (HTTP $($ready.Status)). See scripts\compose.bat logs pandocr-web" }
            Write-Ok "WebUI: $(Get-WebUrl)"
            Show-RuntimeStatus @('--require-model')
            $status = $LASTEXITCODE
            & docker @(Get-ComposeCommand @('*') @('ps', '-a'))
            if ($status -ne 0) { throw 'No model is ready.' }
        }
        default { throw "Unknown action '$action'. Use build, deploy, test or compose." }
    }
    exit 0
}
catch {
    Write-Host ''
    Write-Host "[FAILED] $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
