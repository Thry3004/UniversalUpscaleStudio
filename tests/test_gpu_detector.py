"""Tests for GPU auto-detection and hardware tier classification."""

from core.gpu_detector import (
    GPUTier,
    classify_gpu_tier,
    detect_gpu,
    parse_lspci_output,
    parse_nvidia_smi_output,
)


def test_classify_gpu_tiers() -> None:
    assert classify_gpu_tier("NVIDIA GeForce RTX 2060 SUPER", "NVIDIA") == GPUTier.NVIDIA_TURING_AMPERE
    assert classify_gpu_tier("NVIDIA GeForce RTX 3060", "NVIDIA") == GPUTier.NVIDIA_TURING_AMPERE
    assert classify_gpu_tier("NVIDIA GeForce RTX 4070 Ti", "NVIDIA") == GPUTier.NVIDIA_ADA
    assert classify_gpu_tier("NVIDIA GeForce RTX 5080", "NVIDIA") == GPUTier.NVIDIA_BLACKWELL
    assert classify_gpu_tier("AMD Radeon RX 7800 XT", "AMD") == GPUTier.AMD_INTEL_GENERIC
    assert classify_gpu_tier("Intel(R) Arc(TM) B580 Graphics", "Intel") == GPUTier.AMD_INTEL_GENERIC


def test_parse_nvidia_smi_output() -> None:
    sample = "NVIDIA GeForce RTX 3060, 12288, 621.47\n"
    info = parse_nvidia_smi_output(sample)
    assert info is not None
    assert info.model == "NVIDIA GeForce RTX 3060"
    assert info.vram_mb == 12288
    assert info.vram_gb == 12.0
    assert info.driver_version == "621.47"
    assert info.tier == GPUTier.NVIDIA_TURING_AMPERE
    assert info.supports_dlss_sr is True
    assert info.supports_native_fg is False
    assert info.supports_fp8 is False


def test_parse_lspci_output_prefers_discrete_gpu() -> None:
    sample = (
        "00:02.0 VGA compatible controller [0300]: Intel Corporation Raptor Lake-S UHD Graphics [8086:a780]\n"
        "01:00.0 VGA compatible controller [0300]: NVIDIA Corporation AD104 [GeForce RTX 4070] [10de:2786]\n"
    )
    info = parse_lspci_output(sample)
    assert info is not None
    assert info.vendor == "NVIDIA"
    assert "RTX 4070" in info.model
    assert info.tier == GPUTier.NVIDIA_ADA
    assert info.supports_native_fg is True
    assert info.supports_fp8 is True


def test_live_detect_gpu_returns_valid_info() -> None:
    gpu = detect_gpu()
    assert gpu.model
    assert isinstance(gpu.tier, GPUTier)


def test_nvidia_smi_uses_the_rtx_adapter_on_a_mixed_system() -> None:
    info = parse_nvidia_smi_output("NVIDIA GeForce GTX 1660, 6144, 621.47\nNVIDIA GeForce RTX 3060, 12288, 621.47")
    assert info is not None
    assert info.model.endswith("RTX 3060")
    assert info.vram_mb == 12288


def test_classify_workstation_naming() -> None:
    from core.gpu_detector import GPUTier, classify_gpu_tier

    assert classify_gpu_tier("NVIDIA RTX A4000", "NVIDIA") == GPUTier.NVIDIA_TURING_AMPERE
    assert classify_gpu_tier("Quadro RTX 4000", "NVIDIA") == GPUTier.NVIDIA_TURING_AMPERE
    assert classify_gpu_tier("NVIDIA RTX 2000 Ada Generation", "NVIDIA") == GPUTier.NVIDIA_ADA
    assert (
        classify_gpu_tier("NVIDIA RTX PRO 6000 Blackwell Workstation Edition", "NVIDIA")
        == GPUTier.NVIDIA_BLACKWELL
    )
    assert classify_gpu_tier("NVIDIA GeForce RTX 5080", "NVIDIA") == GPUTier.NVIDIA_BLACKWELL
