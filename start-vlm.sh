#!/usr/bin/env bash
set -euo pipefail

# Compose and the controller already expose just the selected GPU.
GPU_ID="${PANDOCR_GPU_DEVICE_ID:-}"
MODEL_NAME="${PADDLEOCR_VL_MODEL_NAME:-PaddleOCR-VL-1.8-0.9B}"
MIN_TOTAL_MIB="${PANDOCR_VLLM_MIN_TOTAL_MIB:-11264}"
MIN_REQUIRED_MIB="${PANDOCR_VLLM_MIN_REQUIRED_MIB:-6656}"
# Free VRAM left outside vLLM's budget. vLLM's two processes use ~2.9 GiB beyond
# gpu-memory-utilization (CUDA contexts, graphs, workspaces) and paddleocr-vl-api,
# which starts after vLLM, peaks at ~2.6 GiB. With only 512 MiB the GPU is
# over-committed: Windows/WDDM spills to system RAM (several times slower), Linux OOMs.
RESERVE_MIB="${PANDOCR_VLLM_RESERVE_MIB:-6144}"
MAX_RATIO="${PANDOCR_VLLM_MAX_RATIO:-0.88}"
PREFERRED_MIB="${PANDOCR_VLLM_PREFERRED_MIB:-8704}"
CONFIG_PATH="/tmp/vllm_backend_config.yaml"

gpu_memory="$(nvidia-smi ${GPU_ID:+--id="$GPU_ID"} --query-gpu=memory.total,memory.free --format=csv,noheader,nounits | sed -n '1p')"

ratio="$(python3 - "$gpu_memory" "$MIN_TOTAL_MIB" "$MIN_REQUIRED_MIB" "$RESERVE_MIB" "$MAX_RATIO" "$PREFERRED_MIB" <<'PY'
import math
import sys

gpu_memory, min_total_mib, min_required_mib, reserve_mib, max_ratio, preferred_mib = sys.argv[1:]
total_text, free_text = [part.strip() for part in gpu_memory.split(",", 1)]
total_mib = float(total_text)
free_mib = float(free_text)
min_total_mib = float(min_total_mib)
min_required_mib = float(min_required_mib)
reserve_mib = float(reserve_mib)
max_ratio = float(max_ratio)
preferred_mib = float(preferred_mib)

if total_mib < min_total_mib:
    raise SystemExit(
        f"GPU total memory {total_mib:.0f} MiB is below the required {min_total_mib:.0f} MiB."
    )

# Never squeeze vLLM below the budget it runs well with (~5.3 GiB weights plus the
# activation profile for 16384 batched tokens, leaving ~3 GiB KV cache). When even
# that does not fit beside the reserve, fall back to the historical 512 MiB margin.
floor_reserve_mib = min(reserve_mib, 512.0)
usable_mib = max(free_mib - reserve_mib, min(free_mib - floor_reserve_mib, preferred_mib))
if usable_mib < min_required_mib:
    raise SystemExit(
        "Not enough free GPU memory for PaddleOCR-VL: "
        f"free={free_mib:.0f} MiB reserve={floor_reserve_mib:.0f} MiB "
        f"required={min_required_mib:.0f} MiB."
    )

ratio = min(max_ratio, usable_mib / total_mib)
ratio = math.floor(ratio * 100) / 100

min_ratio = min_required_mib / total_mib
if ratio < min_ratio:
    raise SystemExit(
        "Computed vLLM memory ratio is too low: "
        f"ratio={ratio:.2f} minimum={min_ratio:.2f}."
    )

print(f"{ratio:.2f}")
PY
)"

cat > "$CONFIG_PATH" <<EOF
gpu-memory-utilization: $ratio
# The 1.8 preset uses 32768. 16384 (the official vllm serve example) runs as fast
# here (GPU ~93% busy either way) but reserves ~2.2 GiB less for activations, so the
# same budget holds 2.4x the KV cache (3.8 vs 1.6 GiB at ratio 0.56 on 16 GB).
max-num-batched-tokens: 16384
EOF

export VLLM_GPU_MEMORY_UTILIZATION="$ratio"

echo "Detected GPU ${GPU_ID:-0} memory: $gpu_memory MiB; using vLLM gpu-memory-utilization=$ratio"

exec paddleocr genai_server \
  --model_name "$MODEL_NAME" \
  --host 0.0.0.0 \
  --port 8080 \
  --backend vllm \
  --backend_config "$CONFIG_PATH"
