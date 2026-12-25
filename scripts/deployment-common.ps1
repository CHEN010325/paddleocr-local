# Shared by the Windows deployment scripts. Nothing runs when it is dot-sourced.
Set-StrictMode -Version 2.0

$script:RepoRoot = Split-Path -Parent $PSScriptRoot
$script:EnvFiles = @()
$script:ComposeMinimum = [version]'2.32.2'
$script:ModelServices = [ordered]@{
    'paddleocr-vl-1.8' = @('paddleocr-vlm-server', 'paddleocr-vl-api')
    'pp-ocrv6'         = @('paddleocr-ocr-api')
    'unlimited-ocr'    = @('unlimited-ocr-sglang', 'unlimited-ocr-api')
    'ovisocr2'         = @('ovisocr2-api')
    'hpd-parsing'      = @('hpd-parsing-server', 'hpd-parsing-api')
    'navidc-ocr'       = @('navidc-ocr-api')
}
$script:SupportServices = @('pandocr-controller', 'pandocr-office-converter', 'pandocr-web')
$script:PulledServices = @('paddleocr-vlm-server', 'paddleocr-vl-api', 'hpd-parsing-server')
# Host ports, in the order in which docker-compose.yml looks for the settings.
$script:ServicePorts = @{
    'pandocr-web'       = @('PANDOCR_WEB_PORT', '8000')
    'paddleocr-vl-1.8'  = @('PADDLEOCR_VL_API_PORT', '8081')
    'pp-ocrv6'          = @('PPOCR_V6_API_PORT', '8082')
    'unlimited-ocr'     = @('UNLIMITED_OCR_API_PORT', '8083')
    'ovisocr2'          = @('OVISOCR3_API_PORT', 'OVISOCR2_API_PORT', '8084')
    'hpd-parsing'       = @('HPD_PARSING_API_PORT', '8085')
    'navidc-ocr'        = @('NAVIDC_OCR_API_PORT', '8086')
}

function Write-Section { param([string]$Message) Write-Host ""; Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Ok { param([string]$Message) Write-Host "[OK] $Message" -ForegroundColor Green }
function Write-Warn { param([string]$Message) Write-Host "[WARN] $Message" -ForegroundColor Yellow }

function Invoke-Checked {
    param([string]$File, [string[]]$Arguments, [string]$Description)
    Write-Section $Description
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Description failed with exit code $LASTEXITCODE." }
}

function Invoke-Quiet {
    # Output of a program whose failure is an answer, not an error. Windows
    # PowerShell turns redirected error output into a terminating error.
    param([string]$File, [string[]]$Arguments)
    $ErrorActionPreference = 'Continue'
    $output = & $File @Arguments 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return $output
}

function Get-EnvLineValue {
    # The last entry wins, as it does in Compose.
    param([string[]]$Lines, [string]$Key, [string]$DefaultValue)
    $value = $DefaultValue
    $pattern = '^\s*(?:export\s+)?' + [regex]::Escape($Key) + '\s*=\s*(.*?)\s*$'
    foreach ($line in $Lines) {
        if ($line -match $pattern) { $value = $Matches[1] -replace '^(["''])(.*)\1$', '$2' }
    }
    return $value
}

function Get-Setting {
    # Shell variables win over the environment files, and empty means unset.
    param([string[]]$Keys, [string]$DefaultValue = '')
    $lines = @(foreach ($file in $script:EnvFiles) { Get-Content -LiteralPath $file -Encoding UTF8 })
    foreach ($key in $Keys) {
        $value = [Environment]::GetEnvironmentVariable($key, 'Process')
        if ([string]::IsNullOrEmpty($value)) { $value = Get-EnvLineValue $lines $key '' }
        if (-not [string]::IsNullOrWhiteSpace($value)) { return $value.Trim() }
    }
    return $DefaultValue
}

function Get-ServicePort {
    param([string]$Name)
    $names = $script:ServicePorts[$Name]
    $value = Get-Setting $names[0..($names.Count - 2)] $names[-1]
    $number = 0
    if (-not [int]::TryParse($value, [ref]$number) -or $number -lt 1 -or $number -gt 65535) {
        throw "$($names[0]) must be a port between 1 and 65535, not '$value'."
    }
    return $number
}

function Get-WebUrl { return "http://localhost:$(Get-ServicePort 'pandocr-web')" }

function Invoke-WebApi {
    # Result of a request to the WebUI: Status 0 means that nothing answered.
    param([string]$Path)
    $headers = @{}
    $token = Get-Setting 'PANDOCR_API_TOKEN'
    if ($token) { $headers['Authorization'] = "Bearer $token" }
    try {
        $response = Invoke-WebRequest -Uri "$(Get-WebUrl)$Path" -Headers $headers -UseBasicParsing -TimeoutSec 10
        $body = try { $response.Content | ConvertFrom-Json } catch { $null }
        return [pscustomobject]@{ Status = [int]$response.StatusCode; Body = $body }
    }
    catch {
        $failure = $_.Exception.PSObject.Properties['Response']
        $status = if ($failure -and $failure.Value) { [int]$failure.Value.StatusCode } else { 0 }
        return [pscustomobject]@{ Status = $status; Body = $null }
    }
}

function Get-ComputeCapability {
    $values = @(Invoke-Quiet 'nvidia-smi' @('--query-gpu=compute_cap', '--format=csv,noheader') | Where-Object { $_ -match '^\s*\d+\.\d+\s*$' })
    if ($values.Count -eq 0) { return $null }
    return [double]($values[0].Trim())
}

function Get-ContainerIdentity {
    param([string]$Name)
    # Formats with quotes reach Docker differently in each version of PowerShell.
    # Docker prints UTF-8, but a console of Windows may expect another code page,
    # which would damage the names of folders.
    $encoding = [Console]::OutputEncoding
    try {
        [Console]::OutputEncoding = New-Object Text.UTF8Encoding $false
        $labels = Invoke-Quiet 'docker' @('inspect', '--type', 'container', '--format', '{{json .Config.Labels}}', $Name)
    }
    finally { [Console]::OutputEncoding = $encoding }
    if (-not $labels) { return $null }
    $labels = "$labels" | ConvertFrom-Json
    $read = { param($key) if ($labels -and $labels.PSObject.Properties[$key]) { "$($labels.$key)" } else { '' } }
    return [pscustomobject]@{
        Project = & $read 'com.docker.compose.project'
        Service = & $read 'com.docker.compose.service'
        Folder = & $read 'com.docker.compose.project.working_dir'
        EnvFiles = & $read 'com.docker.compose.project.environment_file'
        Image = "$(Invoke-Quiet 'docker' @('inspect', '--type', 'container', '--format', '{{.Config.Image}}', $Name))"
    }
}

function Select-EnvFile {
    # A file that the user names, or the one that the present deployment uses,
    # or the one of the two templates that fits the GPU.
    param([string]$Requested)
    if ([string]::IsNullOrWhiteSpace($Requested)) { $Requested = $env:PANDOCR_ENV_FILE }
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        $path = if ([IO.Path]::IsPathRooted($Requested)) { $Requested } else { Join-Path $script:RepoRoot $Requested }
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Environment file not found: $Requested" }
        return [IO.Path]::GetFullPath($path)
    }
    $web = Get-ContainerIdentity 'pandocr-web'
    $used = if ($web) { @($web.EnvFiles -split ',' | Where-Object { $_ })[0] } else { $null }
    if ($used) {
        $used = [IO.Path]::GetFullPath($used)
        $inside = $used.StartsWith($script:RepoRoot + '\', [StringComparison]::OrdinalIgnoreCase)
        if ($inside -and (Test-Path -LiteralPath $used -PathType Leaf)) { return $used }
    }
    $own = Join-Path $script:RepoRoot 'env.txt'
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { return $own }
    $capability = Get-ComputeCapability
    if ($null -eq $capability) { return $own }
    # Blackwell needs the sm120 images, and they do not fit other GPUs.
    $lines = [string[]](Get-Content -LiteralPath $own -Encoding UTF8)
    $isForBlackwell = (Get-EnvLineValue $lines 'API_IMAGE_TAG_SUFFIX' '') -match 'sm120'
    if ($isForBlackwell -eq ($capability -ge 12)) { return $own }
    if ($isForBlackwell) { return (Join-Path $script:RepoRoot 'env.docker') }
    throw "env.txt selects images without support for this GPU (RTX 50 / Blackwell). Restore the sm120 API_IMAGE_* lines from the repository, or name another file."
}

function Initialize-ControllerToken {
    # The file with the controller's credential, created once and then reused.
    param([string]$BaseEnvFile)
    $path = Join-Path $script:RepoRoot 'tmp\pandocr-runtime.env'
    $null = & (Join-Path $PSScriptRoot 'prepare-runtime-env.ps1') -BaseEnvFile $BaseEnvFile -RuntimeEnvFile $path
    if (-not $? -or -not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw 'Failed to prepare the persistent model-controller credential.'
    }
    Remove-Item Env:PANDOCR_MODEL_CONTROLLER_TOKEN -ErrorAction SilentlyContinue
    return $path
}

function Get-ComposeCommand {
    param([string[]]$Profiles, [string[]]$Arguments)
    $command = @('compose')
    foreach ($file in $script:EnvFiles) { $command += @('--env-file', $file) }
    foreach ($name in $Profiles) { $command += @('--profile', $name) }
    return $command + $Arguments
}

function Get-DeployedModels {
    # The models that have containers, or the default selection of a new deployment.
    $names = @(Invoke-Quiet 'docker' @('ps', '--all', '--format', '{{.Names}}'))
    $found = @($script:ModelServices.Keys | Where-Object { $names -contains $script:ModelServices[$_][-1] })
    if ($found.Count -eq 0) { return @('paddleocr-vl-1.8', 'pp-ocrv6', 'navidc-ocr') }
    return $found
}

function Get-ServicesOfModels {
    param([string[]]$ModelIds, [string]$UnlimitedOcrBackend)
    return @($ModelIds | ForEach-Object { $script:ModelServices[$_] } | Where-Object { $_ -ne 'unlimited-ocr-sglang' -or $UnlimitedOcrBackend -eq 'sglang' })
}

function Update-Images {
    param([string[]]$Services, [switch]$SkipPull, [switch]$SkipBuild)
    $pulled = @($Services | Where-Object { $script:PulledServices -contains $_ })
    # The controller uses the image of the WebUI.
    $built = @($Services | Where-Object { $script:PulledServices -notcontains $_ -and $_ -ne 'pandocr-controller' })
    if ($SkipPull) { Write-Warn 'Skipping image pull.' }
    elseif ($pulled.Count -gt 0) { Invoke-Checked 'docker' (Get-ComposeCommand @('*') (@('pull') + $pulled)) 'Pulling official model images' }
    if ($SkipBuild) { Write-Warn 'Skipping the build of local images.' }
    else { Invoke-Checked 'docker' (Get-ComposeCommand @('*') (@('build') + $built)) 'Building local images' }
}

function Assert-ComposeVersion {
    $text = "$(Invoke-Quiet 'docker' @('compose', 'version', '--short'))".Trim().TrimStart('v')
    if (-not $text) { throw 'Docker Compose was not found. Install or update Docker Desktop.' }
    if ($text -match '^\d+\.\d+\.\d+' -and [version]$Matches[0] -lt $script:ComposeMinimum) {
        throw "Docker Compose $text is too old. Update Docker Desktop: version $script:ComposeMinimum or newer is required."
    }
    Write-Ok "Docker Compose $text"
}

function Get-ProjectName {
    if ($env:COMPOSE_PROJECT_NAME) { return $env:COMPOSE_PROJECT_NAME }
    $line = @(Get-Content -LiteralPath (Join-Path $script:RepoRoot 'docker-compose.yml') -Encoding UTF8 | Where-Object { $_ -match '^name:\s*(\S+)' })[0]
    return ($line -replace '^name:\s*', '').Trim()
}

function Remove-StaleContainers {
    # Containers have fixed names, so those of a copy of this project in another
    # folder, or of a version that set no labels, block new ones. They hold no
    # data: documents, settings and models are in folders on the host.
    $project = Get-ProjectName
    $names = @($script:SupportServices) + @($script:ModelServices.Values | ForEach-Object { $_ })
    foreach ($name in $names) {
        $found = Get-ContainerIdentity $name
        if (-not $found -or $found.Project -eq $project) { continue }
        $ours = if ($found.Project) { $found.Service -eq $name } else { $found.Image -match 'pandocr|paddleocr|hpd-parsing|unlimited-ocr|ovisocr|navidc' }
        if (-not $ours) {
            throw "A container named $name exists, but it does not belong to PaddleOCR Local (image $($found.Image)). Rename or remove it first."
        }
        $folder = $found.Folder
        Write-Warn "Removing the container $name of an earlier deployment$(if ($folder) { " in $folder" })."
        if ($folder -and $name -eq 'pandocr-web' -and [IO.Path]::GetFullPath($folder).TrimEnd('\') -ne $script:RepoRoot) {
            Write-Warn "Its documents stay in $folder\data. Copy that folder to $script:RepoRoot\data to see them here."
        }
        Invoke-Checked 'docker' @('rm', '--force', $name) "Removing $name"
    }
}

function Assert-PortsAvailable {
    # Before a long download, not after it.
    param([string[]]$Names)
    if (-not (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue)) { return }
    $ours = @($script:SupportServices) + @($script:ModelServices.Values | ForEach-Object { $_ })
    foreach ($name in $Names) {
        $port = Get-ServicePort $name
        $setting = $script:ServicePorts[$name][0]
        $containers = @(Invoke-Quiet 'docker' @('ps', '--filter', "publish=$port", '--format', '{{.Names}}') | Where-Object { $_ })
        $foreign = @($containers | Where-Object { $ours -notcontains $_ })
        if ($foreign.Count -gt 0) { throw "Port $port is used by the container $($foreign[0]). Stop it, or set $setting to a free port." }
        if ($containers.Count -gt 0) { continue }
        $listener = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)[0]
        if (-not $listener) { continue }
        $process = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
        $program = if ($process) { $process.ProcessName } else { "process $($listener.OwningProcess)" }
        throw "Port $port is already used by $program. Close it, or set $setting to a free port in the environment file."
    }
}
