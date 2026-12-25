param(
    [string]$EnvFile = "",
    [int]$GpuId = -1,
    [int]$TimeoutSeconds = 1800,
    [string]$Model = "",
    [string]$Models = "",
    [string]$ActiveModel = "",
    [Alias("Backend")]
    [string]$UnlimitedOcrBackend = "",
    [switch]$DryRun,
    [switch]$SkipPull,
    [switch]$SkipBuild,
    [switch]$SkipClean,
    # These two are always on now. They remain so that existing commands work.
    [switch]$ReuseManagedGpu,
    [switch]$AutoUnlimitedOcrHardware,
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "deployment-common.ps1")

# The parameters are script variables as well: keep what the user asked for.
$script:RequestedActiveModel = $ActiveModel
$script:RequestedBackend = $UnlimitedOcrBackend
$script:RuntimeEnv = ""
$script:DiagnosticsShown = $false
$script:ActiveModel = "paddleocr-vl-1.8"
$script:UnlimitedOcrBackend = "transformers"
$script:UnlimitedOcrHardwareProfile = $null
$script:DeployModelIds = @("paddleocr-vl-1.8")
# All models are offered in the WebUI, whichever ones are prepared now.
$script:ModelCatalogIds = [string[]]@($script:ModelServices.Keys)
$script:ModelNames = @{
    "paddleocr-vl-1.8" = "PaddleOCR-VL 1.8"
    "pp-ocrv6" = "PP-OCRv6"
    "unlimited-ocr" = "Unlimited-OCR-2"
    "ovisocr2" = "OvisOCR3"
    "hpd-parsing" = "HPD-Parsing"
    "navidc-ocr" = "NaviDC-OCR"
}
Set-Location -LiteralPath $script:RepoRoot

function Get-UnlimitedOcrHardwareProfile {
    param([object]$Gpu, [string]$RequestedBackend = "auto", [string]$DriverVersion)
    if ($null -eq $Gpu.ComputeCapability -or [double]$Gpu.ComputeCapability -lt 8.0) {
        throw "Unlimited-OCR-2 requires an NVIDIA Ampere-or-newer GPU (sm80+) for the BF16 CUDA 13 runtime. Older/unknown GPUs, AMD, Intel and CPU-only PCs should use the existing PP-OCRv6 CPU entry or an external OCR server."
    }
    try { $driver = [version]$DriverVersion.Trim() }
    catch { throw "Cannot validate the NVIDIA driver version. Update the driver before deploying Unlimited-OCR-2." }
    if ($driver -lt [version]'580.88') {
        throw "Unlimited-OCR-2 uses CUDA 13 and requires Windows NVIDIA driver 580.88 or newer. Detected $DriverVersion. Update the driver first."
    }
    if ($Gpu.TotalMiB -lt 11264) {
        throw "Unlimited-OCR-2 requires a 12GB-or-larger GPU. This GPU has $($Gpu.TotalMiB) MiB. Use the existing PP-OCRv6 CPU/low-VRAM entry or an external OCR server."
    }
    $backend = $RequestedBackend.Trim().ToLowerInvariant()
    if ($backend -eq 'auto' -or -not $backend) { $backend = if ($Gpu.TotalMiB -ge 15360) { 'sglang' } else { 'transformers' } }
    if ($backend -notin @('sglang','transformers')) { throw "Unsupported Unlimited-OCR-2 backend '$RequestedBackend'. Use auto, transformers or sglang." }
    if ($backend -eq 'sglang' -and $Gpu.TotalMiB -lt 15360) {
        throw "The SGLang backend requires a 16GB-or-larger GPU. Use -Backend transformers on this GPU."
    }
    $large = $Gpu.TotalMiB -ge 23040
    $small = $Gpu.TotalMiB -lt 15360
    return [pscustomobject]@{
        Backend = $backend
        ContextLength = $(if ($large) { 65536 } elseif ($small) { 16384 } else { 32768 })
        MaxTokens = $(if ($large) { 57344 } elseif ($small) { 8192 } else { 28672 })
        MemFraction = $(if ($large) { '0.70' } else { '0.65' })
        PdfBatchSize = $(if ($large) { 10 } elseif ($small) { 2 } else { 5 })
        SupportedBackends = $(if ($small) { 'transformers' } else { 'transformers,sglang' })
        TotalMiB = $(if ($backend -eq 'sglang') { 15360 } else { 11264 })
        FreeMiB = $(if ($backend -eq 'sglang') { 12288 } else { 8192 })
    }
}

function Get-GpuList {
    $fields = @("index", "uuid", "name", "compute_cap", "memory.total", "memory.free", "driver_version")
    $output = Invoke-Quiet "nvidia-smi" @("--query-gpu=$($fields -join ',')", "--format=csv,noheader,nounits")
    if ($null -eq $output) {
        # Old drivers do not know compute_cap.
        $output = Invoke-Quiet "nvidia-smi" @("--query-gpu=$(($fields -join ',') -replace 'compute_cap', 'pstate')", "--format=csv,noheader,nounits")
    }
    if ($null -eq $output) { throw "nvidia-smi failed. Please install/update the NVIDIA driver first." }
    $gpus = @(foreach ($line in $output) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        $parts = @($line -split "," | ForEach-Object { $_.Trim() })
        if ($parts.Count -ne $fields.Count -or $parts[4] -notmatch '^\d+' -or $parts[5] -notmatch '^\d+') {
            throw "Unexpected nvidia-smi output: $line"
        }
        [pscustomobject]@{
            Index = [int]$parts[0]
            Uuid = $parts[1]
            Name = $parts[2]
            ComputeCapability = $(if ($parts[3] -match '^\d+\.\d+$') { [double]$parts[3] } else { $null })
            TotalMiB = [int][double]$parts[4]
            FreeMiB = [int][double]$parts[5]
            Driver = $parts[6]
        }
    })
    if ($gpus.Count -eq 0) { throw "No NVIDIA GPU was detected by nvidia-smi." }
    return $gpus
}

function Get-DriverCudaVersion {
    # The newest CUDA version that the driver supports, from the table header.
    $text = (Invoke-Quiet "nvidia-smi" @()) -join "`n"
    if ($text -match 'CUDA(?: UMD)? Version\s*:\s*(\d+\.\d+)') { return [version]$Matches[1] }
    return $null
}

function Test-IsBlackwellGpu {
    param([object]$Gpu)
    if ($null -ne $Gpu.ComputeCapability) { return [double]$Gpu.ComputeCapability -ge 12 }
    return $Gpu.Name -match 'blackwell|rtx\s+50[5-9]0\b'
}

function Format-ComputeCapability {
    param($ComputeCapability)
    if ($null -eq $ComputeCapability) { return "sm=unknown" }
    return "sm" + ([double]$ComputeCapability).ToString("0.0", [Globalization.CultureInfo]::InvariantCulture).Replace(".", "")
}

function Select-Gpu {
    param([object[]]$Gpus, [int]$RequestedGpuId, [string[]]$ModelIds)

    Write-Section "Detected NVIDIA GPUs"
    foreach ($gpu in $Gpus) {
        Write-Host ("GPU {0}: {1} | {2} | total={3} MiB free={4} MiB" -f $gpu.Index, $gpu.Name, (Format-ComputeCapability $gpu.ComputeCapability), $gpu.TotalMiB, $gpu.FreeMiB)
    }
    if ($RequestedGpuId -ge 0) {
        $requested = @($Gpus | Where-Object { $_.Index -eq $RequestedGpuId })
        if ($requested.Count -eq 0) { throw "Requested GPU $RequestedGpuId was not found." }
        return $requested[0]
    }
    # The GPU with the most free memory, among those that can run the models.
    $able = @($Gpus | Where-Object {
        $candidate = $_
        try { Assert-GpuSupportsModels $candidate $ModelIds; $true } catch { $false }
    })
    if ($able.Count -gt 0) { $Gpus = $able }
    return @($Gpus | Sort-Object -Property FreeMiB -Descending)[0]
}

function Resolve-BaseEnvFile {
    param([object]$Gpu, [string]$RequestedEnvFile)
    # Not Select-EnvFile: this script writes the file that a deployment uses.
    if (-not [string]::IsNullOrWhiteSpace($RequestedEnvFile)) { return (Select-EnvFile $RequestedEnvFile) }
    return Join-Path $script:RepoRoot $(if (Test-IsBlackwellGpu $Gpu) { "env.txt" } else { "env.docker" })
}

function Set-EnvLine {
    param([string[]]$Lines, [string]$Key, [string]$Value)
    $pattern = "^\s*" + [regex]::Escape($Key) + "\s*="
    $kept = @($Lines | Where-Object { $_ -notmatch $pattern })
    return [string[]]($kept + "$Key=$Value")
}

function Ensure-EnvLine {
    param([string[]]$Lines, [string]$Key, [string]$Value)
    if (Get-EnvLineValue $Lines $Key "") { return $Lines }
    return Set-EnvLine $Lines $Key $Value
}

function Resolve-ModelId {
    param([string]$Value)
    switch -Regex ($Value.Trim().ToLowerInvariant()) {
        '^(1|vl|paddleocr-?vl(-1\.[68])?)$' { return "paddleocr-vl-1.8" }
        '^(2|ppocr|pp-?ocrv6|ocr)$' { return "pp-ocrv6" }
        '^(3|unlimited|unlimited-ocr(-2)?|uocr2|uow)$' { return "unlimited-ocr" }
        '^(4|ovis|ovisocr[23]?|ovis-ocr[23])$' { return "ovisocr2" }
        '^(5|hpd|hpd-?parsing)$' { return "hpd-parsing" }
        '^(6|navi|navidc(-ocr)?)$' { return "navidc-ocr" }
    }
    throw "Unknown model '$Value'. Use $($script:ModelCatalogIds -join ', '), or its number in the menu (1-6)."
}

function Resolve-DeploymentSelection {
    # -Models: model ids or menu numbers, and the names of a few groups.
    param([string]$RequestedModels, [string]$RequestedBackend)
    $backend = $RequestedBackend.Trim().ToLowerInvariant()
    $ids = @(foreach ($token in @($RequestedModels.ToLowerInvariant() -split "[,\s;]+" | Where-Object { $_ })) {
        if ($token -match 'sglang$') { $backend = "sglang" }
        elseif ($token -eq 'unlimited-ocr-transformers' -and -not $backend) { $backend = "transformers" }
        switch -Regex ($token) {
            '^(core|paddleocr|paddleocr-core)$' { $script:ModelCatalogIds[0..1]; break }
            '^(three|first-three)$' { $script:ModelCatalogIds[0..2]; break }
            '^(four|legacy-four|all-sglang|full-sglang)$' { $script:ModelCatalogIds[0..3]; break }
            '^(all|full|all-five|full-five)$' { $script:ModelCatalogIds; break }
            '^(sglang|unlimited-sglang|unlimited-ocr-(sglang|transformers))$' { "unlimited-ocr"; break }
            default { Resolve-ModelId $token }
        }
    })
    if ($ids.Count -eq 0) { throw "No models were given." }
    return [pscustomobject]@{ ModelIds = [string[]]@($ids | Select-Object -Unique); Backend = $backend }
}

function Read-FriendlyDeploymentSelection {
    Write-Section "Choose the model to start first"
    Write-Host "Only this model is downloaded and started by default."
    Write-Host ""
    Write-Host "  1) PaddleOCR-VL 1.8   Full document parsing (recommended default)"
    Write-Host "  2) PP-OCRv6           Fast text OCR"
    Write-Host "  3) Unlimited-OCR-2      Long-document parsing with SR-SWA"
    Write-Host "  4) OvisOCR3           Document parsing with vLLM"
    Write-Host "  5) HPD-Parsing        High-throughput hierarchical document parsing"
    Write-Host "  6) NaviDC-OCR         Complex documents, tables, and formulas"
    Write-Host ""
    $answer = Read-Answer "Select a model [1]"
    if ([string]::IsNullOrWhiteSpace($answer)) { $answer = "1" }
    $first = Resolve-ModelId $answer
    Write-Ok "First model: $($script:ModelNames[$first])"
    Write-Host ""
    Write-Host "Optional: prepare other models now (they will remain stopped)."
    Write-Host "Enter model numbers separated by commas, or press Enter to skip."
    $additional = Read-Answer "Additional models"
    return Resolve-DeploymentSelection "$first,$additional" $script:RequestedBackend
}

function Read-Answer {
    param([string]$Question)
    $answer = Read-Host $Question
    # Nobody can answer, for example in a scheduled task.
    if ($null -eq $answer) { throw "No answer is possible here. Name the model instead, for example: -Model paddleocr-vl-1.8" }
    return $answer
}

function Read-UnlimitedOcrBackendSelection {
    param([object]$Gpu)
    $recommended = Get-UnlimitedOcrHardwareProfile $Gpu "auto" $Gpu.Driver
    if ($recommended.SupportedBackends -notmatch 'sglang') { return "auto" }
    Write-Section "Choose the Unlimited-OCR-2 backend"
    Write-Host "  1) Auto          $($recommended.Backend) is recommended for this GPU"
    Write-Host "  2) Transformers  Simpler runtime"
    Write-Host "  3) SGLang        CUDA optimized"
    Write-Host ""
    switch ((Read-Answer "Select a backend [1]").Trim()) {
        { $_ -in @("", "1") } { return "auto" }
        "2" { return "transformers" }
        "3" { return "sglang" }
    }
    throw "Unknown backend selection. Use 1, 2, or 3."
}

function Confirm-DeploymentPlan {
    Write-Section "Review deployment"
    Write-Host "GPU:                 $($script:SelectedGpu.Index) - $($script:SelectedGpu.Name)"
    Write-Host "Starts first:        $($script:ModelNames[$script:ActiveModel])"
    Write-Host "Models prepared now: $((@($script:DeployModelIds | ForEach-Object { $script:ModelNames[$_] })) -join ', ')"
    if ($script:DeployModelIds -contains "unlimited-ocr") { Write-Host "Unlimited backend:   $script:UnlimitedOcrBackend" }
    Write-Host "Other models remain visible in the WebUI and can be deployed later."
    Write-Host ""
    $answer = Read-Answer "Start downloading and deploying? [Y/n]"
    return $answer.Trim().ToLowerInvariant() -in @("", "y", "yes")
}

function Get-ModelRequirement {
    # Cuda is the version of the image. NVIDIA's images do not start with a driver
    # that supports less. The Paddle images only document theirs.
    param([string]$ModelId, [object]$Gpu)
    $old = $null -ne $Gpu.ComputeCapability -and [double]$Gpu.ComputeCapability -lt 8.0
    switch ($ModelId) {
        "paddleocr-vl-1.8" { return @{ TotalMiB = 11264; FreeMiB = 6656; Compute = 7.0; Cuda = "" } }
        "pp-ocrv6" { return @{ TotalMiB = 4096; FreeMiB = 4096; Compute = 7.0; Cuda = "" } }
        "unlimited-ocr" { return @{ TotalMiB = 11264; FreeMiB = 8192; Compute = 8.0; Cuda = "13.0" } }
        # Volta and Turing get the CUDA 12.6 Transformers image.
        "ovisocr2" { return @{ TotalMiB = 7680; FreeMiB = 6656; Compute = 7.0; Cuda = $(if ($old) { "12.6" } else { "12.9" }) } }
        "hpd-parsing" { return @{ TotalMiB = 7680; FreeMiB = 6656; Compute = 7.0; Cuda = "12.8" } }
        "navidc-ocr" { return @{ TotalMiB = 7680; FreeMiB = 6656; Compute = 7.5; Cuda = "12.9" } }
    }
    throw "No GPU requirement is defined for model '$ModelId'."
}

function Assert-GpuSupportsModels {
    # What another program cannot change, so before anything is downloaded.
    param([object]$Gpu, [string[]]$ModelIds, $DriverCuda = $null)
    foreach ($id in $ModelIds) {
        $needs = Get-ModelRequirement $id $Gpu
        $name = $script:ModelNames[$id]
        if ($null -ne $Gpu.ComputeCapability -and [double]$Gpu.ComputeCapability -lt $needs.Compute) {
            throw "$name requires compute capability $(Format-ComputeCapability $needs.Compute) or newer. GPU $($Gpu.Index) ($($Gpu.Name)) is $(Format-ComputeCapability $Gpu.ComputeCapability)."
        }
        if ($Gpu.TotalMiB -lt $needs.TotalMiB) {
            throw "$name requires at least $($needs.TotalMiB) MiB of GPU memory. GPU $($Gpu.Index) ($($Gpu.Name)) has $($Gpu.TotalMiB) MiB."
        }
        if ($DriverCuda -and $needs.Cuda -and $DriverCuda -lt [version]$needs.Cuda) {
            throw "$name uses CUDA $($needs.Cuda), but the NVIDIA driver $($Gpu.Driver) supports CUDA $DriverCuda. Update the driver first."
        }
    }
}

function Test-ManagedModelRunning {
    # A model of ours holds GPU memory that the controller releases.
    $names = @($script:ModelServices.Values | ForEach-Object { $_ })
    foreach ($name in @(Invoke-Quiet "docker" @("ps", "--format", "{{.Names}}"))) {
        if ($names -contains $name) { return $true }
    }
    return $false
}

function Get-DeploymentServiceList {
    return [string[]](@($script:SupportServices) + @(Get-ServicesOfModels $script:DeployModelIds $script:UnlimitedOcrBackend))
}

function New-RuntimeEnvFile {
    param([string]$BaseEnvFile, [object]$Gpu)

    $controllerLines = [string[]](Get-Content -LiteralPath (Initialize-ControllerToken $BaseEnvFile) -Encoding UTF8)
    $controllerToken = Get-EnvLineValue $controllerLines "PANDOCR_MODEL_CONTROLLER_TOKEN" ""
    $runtimeEnv = Join-Path $script:RepoRoot "tmp\windows-one-click.env"
    $lines = [string[]](Get-Content -LiteralPath $BaseEnvFile -Encoding UTF8)
    $gitCommit = "$(if (Get-Command git -ErrorAction SilentlyContinue) { Invoke-Quiet 'git' @('-C', $script:RepoRoot, 'rev-parse', '--short', 'HEAD') })".Trim()

    $settings = [ordered]@{
        PANDOCR_GPU_DEVICE_ID = $Gpu.Index
        PANDOCR_GIT_COMMIT = $gitCommit
        PANDOCR_MODEL_CONTROLLER_TOKEN = $controllerToken
        PANDOCR_ACTIVE_MODEL_ON_START = $script:ActiveModel
        PANDOCR_MODEL_CATALOG = $script:ModelCatalogIds -join ","
        PANDOCR_ENABLE_OVISOCR2 = 1
        PANDOCR_ENABLE_HPD_PARSING = 1
        PANDOCR_ENABLE_NAVIDC_OCR = 1
        PANDOCR_ENABLE_UNLIMITED_OCR = [int]($script:DeployModelIds -contains "unlimited-ocr")
        UNLIMITED_OCR_MODEL_NAME = "baidu/Unlimited-OCR-2"
        UNLIMITED_OCR_MODEL_REVISION = "9cf077c4b206e0e2a31879df937b0b0bcba3661c"
        UNLIMITED_OCR_BACKEND = $script:UnlimitedOcrBackend
    }
    # Volta/Turing cannot use the default BF16/CUDA12.9 vLLM runtime. Keep the
    # choice for later switches, even if these models are not prepared now.
    if ($null -ne $Gpu.ComputeCapability -and [double]$Gpu.ComputeCapability -lt 8.0) {
        $settings += [ordered]@{
            OVISOCR3_DOCKERFILE = "Dockerfile.ovisocr3-transformers"
            OVISOCR3_IMAGE = "pandocr-ovisocr3-transformers-cu126:latest"
            OVISOCR3_BACKEND = "transformers"
            OVISOCR3_TRANSFORMERS_DTYPE = "float16"
            OVISOCR3_TRANSFORMERS_DEVICE = "cuda"
            OVISOCR3_MAX_PIXELS = 1048576
            OVISOCR3_RELEASE_CUDA_CACHE = 1
            NAVIDC_OCR_BACKEND = "transformers"
            NAVIDC_OCR_DTYPE = "float16"
        }
    }
    if ($script:UnlimitedOcrHardwareProfile) {
        $hardware = $script:UnlimitedOcrHardwareProfile
        $settings += [ordered]@{
            UNLIMITED_OCR_CONTEXT_LENGTH = $hardware.ContextLength
            UNLIMITED_OCR_MAX_TOKENS = $hardware.MaxTokens
            UNLIMITED_OCR_SGLANG_MAX_TOKENS = $hardware.MaxTokens
            UNLIMITED_OCR_MEM_FRACTION_STATIC = $hardware.MemFraction
            UNLIMITED_OCR_RECOMMENDED_PDF_BATCH_SIZE = $hardware.PdfBatchSize
            UNLIMITED_OCR_SUPPORTED_BACKENDS = $hardware.SupportedBackends
            UNLIMITED_OCR_MINIMUM_FREE_MIB = $hardware.FreeMiB
            PANDOCR_MAX_CONCURRENT_OCR = 1
        }
    }
    foreach ($entry in $settings.GetEnumerator()) { $lines = Set-EnvLine $lines $entry.Key ([string]$entry.Value) }
    # Everything else has its default in docker-compose.yml.
    $lines = Ensure-EnvLine $lines "PANDOCR_MODEL_CONTROL" "docker"
    [System.IO.File]::WriteAllLines($runtimeEnv, $lines, [System.Text.UTF8Encoding]::new($false))
    return $runtimeEnv
}

function Set-UnlimitedOcrRuntimeSetting {
    # The WebUI's own choice of the backend would win over the environment file.
    if ($script:DeployModelIds -notcontains "unlimited-ocr") { return }
    $path = Join-Path $script:RepoRoot "data\runtime-settings.json"
    $settings = [pscustomobject]@{}
    if (Test-Path -LiteralPath $path) {
        try { $settings = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json }
        catch { Write-Warn "Could not read existing runtime settings. Rewriting $path." }
        if ($settings -isnot [pscustomobject]) { $settings = [pscustomobject]@{} }
    }
    $settings | Add-Member -NotePropertyName unlimitedOcrBackend -NotePropertyValue $script:UnlimitedOcrBackend -Force
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
    [System.IO.File]::WriteAllText($path, ($settings | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))
    Write-Ok "Persisted Unlimited-OCR-2 backend: $script:UnlimitedOcrBackend"
}

function Get-ContainerStatus {
    param([string]$Name)
    $status = Invoke-Quiet "docker" @("inspect", "--type", "container", "--format", "{{.State.Status}}", $Name)
    return $(if ($status) { "$status".Trim() } else { "missing" })
}

function Show-Diagnostics {
    if ($script:DiagnosticsShown -or -not $script:RuntimeEnv) { return }
    $script:DiagnosticsShown = $true
    $ErrorActionPreference = "Continue"
    Write-Section "Service status"
    & docker @(Get-ComposeCommand @("*") @("ps", "-a"))
    foreach ($service in (Get-DeploymentServiceList)) {
        Write-Section "Recent logs: $service"
        & docker @(Get-ComposeCommand @("*") @("logs", "--tail=160", $service))
    }
}

function Wait-ForServices {
    param([int]$Timeout)
    Write-Section "Waiting for the WebUI and $($script:ModelNames[$script:ActiveModel])"
    $deadline = (Get-Date).AddSeconds($Timeout)
    $lastLine = ""
    while ((Get-Date) -lt $deadline) {
        $reply = Invoke-WebApi "/api/model-runtime"
        if ($reply.Status -in @(401, 403)) {
            throw "The WebUI refused the API token (HTTP $($reply.Status)). PANDOCR_API_TOKEN in this window or in $script:RuntimeEnv differs from the one in use."
        }
        $line = "WebUI: HTTP $($reply.Status)"
        $runtime = $reply.Body
        if ($runtime) {
            if (-not $runtime.controlAvailable) { throw "WebUI is running, but Docker model runtime control is not available." }
            if ($runtime.exclusivityViolation) { throw "Single-model invariant violated. Running models: $($runtime.runningModelIds -join ', ')." }
            # The model answers a few seconds before the controller lets documents through.
            if (@($runtime.readyModelIds) -contains $script:ActiveModel -and $runtime.operation.state -ne "switching") {
                Write-Ok "$($script:ModelNames[$script:ActiveModel]) is ready."
                return
            }
            $line = "$($runtime.operation.state): $($runtime.operation.message)"
            if ($runtime.operation.state -eq "error") {
                throw $(if ($runtime.operation.message) { [string]$runtime.operation.message } else { "Model runtime reported an error." })
            }
        }
        foreach ($service in $script:SupportServices) {
            if ((Get-ContainerStatus $service) -in @("exited", "dead", "missing")) { throw "$service stopped before it became ready." }
        }
        if ($line -ne $lastLine) { Write-Host $line; $lastLine = $line }
        Start-Sleep -Seconds 5
    }
    throw "Timed out after $Timeout seconds while waiting for WebUI and $script:ActiveModel."
}

function Test-DockerGpu {
    # In the image of a selected model, before the present deployment is replaced.
    # Its adapter service may have no GPU, but its first service always has one.
    $service = @(Get-ServicesOfModels $script:DeployModelIds[0] $script:UnlimitedOcrBackend)[0]
    $run = @("run", "--pull", "never", "--rm", "--no-deps", "--entrypoint")
    Write-Section "Checking Docker GPU access"
    $visible = Invoke-Quiet "docker" (Get-ComposeCommand @("*") ($run + @("nvidia-smi", $service, "--query-gpu=uuid", "--format=csv,noheader")))
    if (-not $visible) { throw "Docker cannot use the GPU. Enable the WSL 2 backend in Docker Desktop, and update the NVIDIA driver." }
    # WSL shows all GPUs to a container. The controller then selects ours by number.
    if (@($visible | ForEach-Object { "$_".Trim() }) -notcontains $script:SelectedGpu.Uuid) {
        throw "Docker offers another GPU ($($visible -join ', ')) than the selected one ($($script:SelectedGpu.Uuid)). Choose it with -GpuId."
    }
    Write-Ok "GPU $($script:SelectedGpu.Index) is available in Docker."
    if ($script:DeployModelIds -contains "unlimited-ocr") {
        $probe = "import torch; assert torch.cuda.is_available(), 'CUDA GPU is unavailable in Docker'; assert torch.cuda.is_bf16_supported(), 'The selected GPU lacks native BF16'; x=torch.ones((16,16),device='cuda',dtype=torch.bfloat16); y=x@x; torch.cuda.synchronize(); print('CUDA BF16 probe passed:',torch.cuda.get_device_name(0),float(y[0,0]))"
        Invoke-Checked "docker" (Get-ComposeCommand @("*") ($run + @("python", "unlimited-ocr-api", "-c", $probe))) "Checking CUDA BF16"
    }
}

try {
    Write-Section "PaddleOCR Local Windows one-click deployment"
    Write-Host "Repository: $script:RepoRoot"

    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw "docker was not found. Please install Docker Desktop and start it." }
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
        throw "nvidia-smi was not found. Please install/update the NVIDIA driver. AMD/Intel/CPU-only PCs should use the existing PP-OCRv6 CPU entry; this CUDA model cannot be automatically deployed there."
    }
    if ($Model -and $Models) {
        throw "Use either -Model for the simple single-model flow or -Models for the advanced multi-model flow, not both."
    }

    . (Join-Path $PSScriptRoot "docker-desktop-runtime.ps1")
    Write-Section "Checking Docker Desktop"
    Ensure-DockerDesktopReady -DryRun:$DryRun
    Assert-ComposeVersion

    $interactive = -not $Model -and -not $Models
    $selection = if ($interactive) { Read-FriendlyDeploymentSelection }
        elseif ($Model) { Resolve-DeploymentSelection (Resolve-ModelId $Model) $script:RequestedBackend }
        else { Resolve-DeploymentSelection $Models $script:RequestedBackend }
    $script:DeployModelIds = $selection.ModelIds
    $script:ActiveModel = if ($script:RequestedActiveModel) { Resolve-ModelId $script:RequestedActiveModel } else { $script:DeployModelIds[0] }
    if ($script:DeployModelIds -notcontains $script:ActiveModel) { throw "Active model '$script:ActiveModel' is not included in the deployment selection." }
    Write-Ok "Selected models to deploy now: $((@($script:DeployModelIds | ForEach-Object { $script:ModelNames[$_] })) -join ', ')"

    $gpu = Select-Gpu (Get-GpuList) $GpuId $script:DeployModelIds
    $script:SelectedGpu = $gpu
    Write-Ok ("Selected GPU {0}: {1}" -f $gpu.Index, $gpu.Name)
    $driverCuda = Get-DriverCudaVersion
    if ($null -eq $driverCuda) { Write-Warn "Could not read the CUDA version that the NVIDIA driver supports." }
    Assert-GpuSupportsModels $gpu $script:DeployModelIds $driverCuda

    $requirements = @($script:DeployModelIds | ForEach-Object { Get-ModelRequirement $_ $gpu })
    if ($script:DeployModelIds -contains "unlimited-ocr") {
        $backend = $selection.Backend
        if ($interactive -and -not $backend) { $backend = Read-UnlimitedOcrBackendSelection $gpu }
        $hardware = Get-UnlimitedOcrHardwareProfile $gpu $backend $gpu.Driver
        $script:UnlimitedOcrHardwareProfile = $hardware
        $script:UnlimitedOcrBackend = $hardware.Backend
        $requirements += @{ FreeMiB = $hardware.FreeMiB }
        $osType, $memory = "$(Invoke-Quiet 'docker' @('info', '--format', '{{.OSType}} {{.MemTotal}}'))" -split ' ', 2
        if ($osType -ne 'linux') { throw "Unlimited-OCR-2 requires Docker Linux containers. Switch Docker Desktop to Linux containers." }
        if ([long]$memory -lt 8GB) { throw "Docker/WSL has less than 8GB RAM. Increase its memory allocation before deploying Unlimited-OCR-2; 12GB or more is recommended." }
        Write-Ok "Unlimited-OCR-2: $($hardware.Backend), context=$($hardware.ContextLength), output=$($hardware.MaxTokens), PDF batch=$($hardware.PdfBatchSize)."
    }

    $freeMiB = ($requirements | ForEach-Object { $_.FreeMiB } | Measure-Object -Maximum).Maximum
    if ($gpu.FreeMiB -lt $freeMiB) {
        if (-not (Test-ManagedModelRunning)) {
            throw "GPU $($gpu.Index) has only $($gpu.FreeMiB) MiB free VRAM; the selected models need $freeMiB MiB. Close GPU-heavy apps or choose another GPU with -GpuId."
        }
        Write-Warn "A model of this project occupies VRAM. It is stopped, and the release of its GPU memory verified, before the selected model starts."
    }

    $baseEnv = Resolve-BaseEnvFile -Gpu $gpu -RequestedEnvFile $EnvFile
    $script:RuntimeEnv = New-RuntimeEnvFile -BaseEnvFile $baseEnv -Gpu $gpu
    $script:EnvFiles = @($script:RuntimeEnv)
    Write-Ok "Base env: $baseEnv"
    Write-Ok "Runtime env: $script:RuntimeEnv"
    Assert-PortsAvailable (@("pandocr-web") + $script:DeployModelIds)
    Invoke-Checked "docker" (Get-ComposeCommand @("*") @("config", "--quiet")) "Validating Docker Compose config"

    if ($DryRun) {
        Write-Section "Dry run complete"
        Write-Host "Selected GPU: $($gpu.Index) - $($gpu.Name)"
        Write-Host "Selected deployment models: $($script:DeployModelIds -join ', ')"
        Write-Host "WebUI model catalog: $($script:ModelCatalogIds -join ', ')"
        Write-Host "Active model on startup: $script:ActiveModel"
        Write-Host "Services to create: $((Get-DeploymentServiceList) -join ', ')"
        Write-Host "WebUI address: $(Get-WebUrl)"
        Write-Host "No images were pulled, built, or started."
        exit 0
    }
    if ($interactive -and -not (Confirm-DeploymentPlan)) {
        Write-Section "Deployment cancelled"
        Write-Host "No images or containers were changed."
        exit 0
    }

    $services = Get-DeploymentServiceList
    Update-Images $services -SkipPull:$SkipPull -SkipBuild:$SkipBuild

    # From here on the present deployment is replaced. Everything that can fail
    # because of the computer has been checked.
    Test-DockerGpu
    Set-UnlimitedOcrRuntimeSetting
    Remove-StaleContainers
    if ($SkipClean) { Write-Warn "Skipping old-container cleanup." }
    else { Invoke-Checked "docker" (Get-ComposeCommand @("*") @("down", "--remove-orphans")) "Clearing old containers" }
    # Images were built/pulled above (or explicitly supplied with -SkipBuild).
    # Override pull_policy: build so that container creation does not rebuild them.
    Invoke-Checked "docker" (Get-ComposeCommand @("*") (@("up", "-d", "--no-start", "--force-recreate", "--no-build", "--pull", "never") + $services)) "Creating selected PaddleOCR Local containers"
    Invoke-Checked "docker" (Get-ComposeCommand @("*") (@("start") + $script:SupportServices)) "Starting WebUI and isolated support services"
    Wait-ForServices -Timeout $TimeoutSeconds

    Write-Section "Deployment complete"
    Write-Host "WebUI: $(Get-WebUrl)"
    foreach ($id in $script:DeployModelIds) { Write-Host "$($script:ModelNames[$id]) API health: http://localhost:$(Get-ServicePort $id)/health" }
    Write-Host "Active model on startup: $script:ActiveModel. When you select another model, the controller fully stops the current model and releases its GPU memory before starting the selected model."
    Write-Host "Useful logs: scripts\compose.bat logs -f"
    if (-not $NoOpen) { Start-Process (Get-WebUrl) }
    exit 0
}
catch {
    Write-Host ""
    Write-Host "[FAILED] $($_.Exception.Message)" -ForegroundColor Red
    Show-Diagnostics
    exit 1
}
