"""Machine verification and DLPerf-style scoring.

The real DLPerf is a calibration fitted to years of observed job outcomes, which
is not something a new marketplace can copy. What *is* copyable is its shape: a
single scalar predicting deep-learning throughput, anchored so that published
reference points land near their real values (V100 ~= 21, 2080 Ti ~= 14,
1080 Ti ~= 10), then derated by whatever the host's own hardware bottlenecks are.

Treat this as a placeholder for a fitted model, not as the real thing.
"""
import os

# Escape hatch for demonstrating the stack on hosts that lack the NVIDIA
# Container Toolkit. Never enable this in production; see unmet_requirements.
ALLOW_NO_PASSTHROUGH = os.environ.get("ALLOW_NO_GPU_PASSTHROUGH") == "1"

# Per-GPU reference scores, anchored on the three values Vast.ai publishes.
GPU_BASE_DLPERF = {
    "H200": 78.0,
    "H100 SXM": 62.0,
    "H100 PCIE": 55.0,
    "H100 NVL": 57.0,
    "A100 SXM4": 39.0,
    "A100 PCIE": 35.0,
    "L40S": 30.0,
    "RTX 5090": 34.0,
    "RTX 4090": 27.0,
    "RTX A6000": 22.0,
    "RTX 6000Ada": 31.0,
    "RTX 3090": 17.0,
    "A40": 21.0,
    "L4": 12.0,
    "Tesla V100": 21.0,
    "RTX 2080 Ti": 14.0,
    "GTX 1080 Ti": 10.0,
    "Tesla T4": 8.0,
    "RTX 3060": 9.0,
    # Grace-Blackwell desktop part. Unified memory, so it reports host RAM as
    # VRAM; strong for its size but not a datacenter SXM module.
    "GB10": 24.0,
    "B200": 95.0,
    "RTX 5080": 24.0,
    "Quadro P5000": 5.0,
    "Quadro P4000": 3.5,
    "RTX A4000": 11.0,
    "RTX A5000": 15.0,
}
DEFAULT_DLPERF = 6.0

# Minimum bar to list at all, mirroring the real host self-test thresholds.
MIN_CUDA = 11.8
MIN_RELIABILITY = 0.90
MIN_DIRECT_PORTS = 3
MIN_PCIE_BW = 2.85  # GB/s
MIN_INET_DOWN = 100.0  # Mbps
MIN_INET_UP = 20.0  # Mbps
MIN_CPU_CORES_PER_GPU = 2
MIN_CPU_RAM_MB_PER_GPU = 8000

# How much free disk a host must offer before it can list. This is a marketplace
# policy choice rather than a hardware fact — an operator serving small
# inference containers can set it far lower than one serving training jobs — so
# it is configurable. Renters see the actual figure as `disk_space` on the offer.
MIN_DISK_GB = float(os.environ.get("MIN_DISK_GB", "40"))


def dlperf_for(machine) -> float:
    """Single-GPU DLPerf, derated for host-side bottlenecks."""
    base = GPU_BASE_DLPERF.get(machine.gpu_name or "", DEFAULT_DLPERF)

    # A starved PCIe link throttles data-loading well before the GPU saturates.
    pcie = machine.pcie_bw_gbps or 0.0
    if pcie and pcie < 6.0:
        base *= max(0.6, pcie / 6.0)

    # Too few cores or too little host RAM per GPU stalls the input pipeline.
    if machine.num_gpus:
        cores_per_gpu = (machine.cpu_cores or 0) / machine.num_gpus
        ram_per_gpu = (machine.cpu_ram_mb or 0) / machine.num_gpus
        if cores_per_gpu and cores_per_gpu < 4:
            base *= max(0.7, cores_per_gpu / 4.0)
        if ram_per_gpu and ram_per_gpu < 16000:
            base *= max(0.75, ram_per_gpu / 16000.0)

    return round(base, 4)


def unmet_requirements(machine) -> list[str]:
    """Reasons a machine cannot be verified. Empty list means it passes."""
    reasons = []
    if (machine.cuda_max_good or 0) < MIN_CUDA:
        reasons.append(f"CUDA {machine.cuda_max_good} < {MIN_CUDA}")
    if (machine.reliability or 0) <= MIN_RELIABILITY:
        reasons.append(f"reliability {machine.reliability:.3f} <= {MIN_RELIABILITY}")
    if (machine.direct_port_count or 0) <= MIN_DIRECT_PORTS:
        reasons.append(f"direct_port_count {machine.direct_port_count} <= {MIN_DIRECT_PORTS}")
    if (machine.pcie_bw_gbps or 0) <= MIN_PCIE_BW:
        reasons.append(f"pcie_bw {machine.pcie_bw_gbps} <= {MIN_PCIE_BW} GB/s")
    if (machine.inet_down_mbps or 0) < MIN_INET_DOWN:
        reasons.append(f"inet_down {machine.inet_down_mbps} < {MIN_INET_DOWN} Mbps")
    if (machine.inet_up_mbps or 0) < MIN_INET_UP:
        reasons.append(f"inet_up {machine.inet_up_mbps} < {MIN_INET_UP} Mbps")
    if (machine.disk_space_gb or 0) < MIN_DISK_GB:
        reasons.append(f"disk_space {machine.disk_space_gb} < {MIN_DISK_GB} GB")
    if machine.num_gpus:
        if (machine.cpu_cores or 0) / machine.num_gpus < MIN_CPU_CORES_PER_GPU:
            reasons.append("fewer than 2 CPU cores per GPU")
        if (machine.cpu_ram_mb or 0) / machine.num_gpus < MIN_CPU_RAM_MB_PER_GPU:
            reasons.append("less than 8 GB system RAM per GPU")
    else:
        reasons.append("no GPUs detected")

    # The decisive check. Renting out a GPU you cannot actually place inside a
    # container sells something that does not exist, so this gates listing.
    #
    # ALLOW_NO_GPU_PASSTHROUGH exists so the stack can be demonstrated on hosts
    # without the NVIDIA Container Toolkit installed. It must never be set in a
    # real deployment: it lets a machine advertise GPUs it cannot deliver.
    if not machine.gpu_passthrough and not ALLOW_NO_PASSTHROUGH:
        reasons.append(
            f"GPU passthrough unavailable: {machine.passthrough_msg or 'unknown'}"
        )
    return reasons


def evaluate(machine) -> list[str]:
    """Recompute DLPerf and the verified flag. Returns the unmet reasons."""
    machine.dlperf = dlperf_for(machine)
    reasons = unmet_requirements(machine)
    machine.verified = not reasons
    return reasons
