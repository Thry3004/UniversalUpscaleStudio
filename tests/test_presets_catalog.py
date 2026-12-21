"""Tests for the DLSS, Ray Reconstruction, and Frame Generation presets catalog."""

from core.gpu_detector import GPUTier
from core.presets_catalog import (
    DLSS_SR_PRESETS,
    FRAME_GENERATION_PRESETS,
    RAY_RECONSTRUCTION_PRESETS,
    get_preset,
    get_recommended_profile,
)


def test_all_required_presets_exist_and_have_descriptions() -> None:
    assert [p.id for p in DLSS_SR_PRESETS] == ["default", "E", "F", "J", "K", "M", "L"]
    assert [p.id for p in RAY_RECONSTRUCTION_PRESETS] == ["default", "ABC", "D", "E", "F"]
    assert [p.id for p in FRAME_GENERATION_PRESETS] == [
        "none",
        "fsr3_nukem",
        "fsr31_optiscaler",
        "dlss_fg_sm86",
        "native_dlss_fg",
    ]

    for group in (DLSS_SR_PRESETS, RAY_RECONSTRUCTION_PRESETS, FRAME_GENERATION_PRESETS):
        for item in group:
            assert item.nome
            assert item.arquitetura
            assert item.impacto_performance
            assert item.descricao_tecnica
            for tier in GPUTier:
                rec = item.recomendacao_dinamica(tier)
                assert rec.status in {"recommended", "compatible", "caution", "unsupported"}
                assert rec.badge
                assert rec.mensagem


def test_rtx_30_recommendations_favor_preset_k_and_warn_on_m_and_native_fg() -> None:
    rec_k = get_preset("dlss_sr", "K").recomendacao_dinamica(GPUTier.NVIDIA_TURING_AMPERE)
    rec_m = get_preset("dlss_sr", "M").recomendacao_dinamica(GPUTier.NVIDIA_TURING_AMPERE)
    rec_native_fg = get_preset("frame_gen", "native_dlss_fg").recomendacao_dinamica(
        GPUTier.NVIDIA_TURING_AMPERE
    )
    assert rec_k.status == "recommended"
    assert rec_m.status == "caution"
    assert rec_native_fg.status == "unsupported"


def test_amd_intel_routes_to_optiscaler_and_blocks_nvidia_presets() -> None:
    rec_k = get_preset("dlss_sr", "K").recomendacao_dinamica(GPUTier.AMD_INTEL_GENERIC)
    rec_opti = get_preset("frame_gen", "fsr31_optiscaler").recomendacao_dinamica(
        GPUTier.AMD_INTEL_GENERIC
    )
    assert rec_k.status == "unsupported"
    assert rec_opti.status == "recommended"


def test_recommended_profiles_per_tier() -> None:
    assert get_recommended_profile(GPUTier.NVIDIA_TURING_AMPERE)["dlss_sr"] == "K"
    assert get_recommended_profile(GPUTier.NVIDIA_ADA)["frame_gen"] == "native_dlss_fg"
    assert get_recommended_profile(GPUTier.NVIDIA_BLACKWELL)["dlss_sr"] == "L"
    assert get_recommended_profile(GPUTier.AMD_INTEL_GENERIC)["frame_gen"] == "fsr31_optiscaler"
