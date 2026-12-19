"""Tested Minecraft upscaling combinations and per-GPU profiles.

Only exact, tested combinations are allowed. Every file is identified by its SHA-256,
checked against the hash published by Modrinth before it was added here.
"""

from __future__ import annotations

from dataclasses import dataclass

from core.gpu_detector import GPUInfo, GPUTier, is_integrated_gpu, nvidia_architecture

STATUS_READY = "ready"
STATUS_TESTING = "testing"
STATUS_BLOCKED = "blocked"

SUPER_RESOLUTION_MOD_ID = "super_resolution"
WISTERIA_MOD_ID = "wisteria"

# Taken from the `[INCOMPATIBLE]` dependencies declared in Super Resolution's mods.toml,
# plus OptiFine, which replaces the renderer.
INCOMPATIBLE_MODS: dict[str, str] = {
    "optifine": "OptiFine",
    "resolutioncontrol": "Resolution Control",
    "resolutioncontrol-plus": "Resolution Control+",
    "resolutioncontrol-plus-plus": "Resolution Control++",
    "renderscale": "RenderScale",
    "gpu_booster": "GPU Booster",
    "gpu_tape": "GPU Tape",
}

MIN_LINUX_GLIBC = (2, 38)


@dataclass(frozen=True, slots=True)
class CatalogFile:
    """A third-party file the user downloads from its official page into mods_repo."""

    key: str
    display_name: str
    kind: str  # "mod" | "shaderpack"
    file_name: str
    sha256: str
    size: int
    url: str
    page_url: str
    license: str
    mod_id: str | None = None
    version: str | None = None

    @property
    def dest_rel(self) -> str:
        return f"{'mods' if self.kind == 'mod' else 'shaderpacks'}/{self.file_name}"


@dataclass(frozen=True, slots=True)
class TestedCombo:
    """An exact Minecraft + loader combination validated with a set of files."""

    id: str
    description: str
    minecraft_version: str
    loader: str
    loader_versions: tuple[str, ...]
    required_mods: dict[str, str]
    super_resolution: CatalogFile
    shaders: dict[str, CatalogFile]


@dataclass(frozen=True, slots=True)
class RecommendedSetting:
    """A Super Resolution option shown to the user (the app never writes the mod config)."""

    label: str
    value: str
    config_key: str = ""


@dataclass(frozen=True, slots=True)
class MinecraftProfile:
    """What to install and how to configure it for a class of computer."""

    id: str
    name: str
    status: str
    summary: str
    shader_key: str
    settings: tuple[RecommendedSetting, ...]
    notes: tuple[str, ...] = ()

    @property
    def status_label(self) -> str:
        return {
            STATUS_READY: "Testado",
            STATUS_TESTING: "A testar",
            STATUS_BLOCKED: "Indisponível",
        }.get(self.status, self.status)


SUPER_RESOLUTION_FORGE_1201 = CatalogFile(
    key="super_resolution_forge_1.20.1_0.9.3-alpha.2",
    display_name="Super Resolution 0.9.3-alpha.2 (Forge 1.20.1)",
    kind="mod",
    file_name="super_resolution-forge-1.20.1-0.9.3-alpha.2+opengl.jar",
    sha256="945fd373428d6b6ee264f2a9473de6084e2b7978fda0bb25f4115d7d15dabaab",
    size=33435432,
    url="https://cdn.modrinth.com/data/Hf3Qz2H3/versions/hWRg19ci/super_resolution-forge-1.20.1-0.9.3-alpha.2%2Bopengl.jar",
    page_url="https://modrinth.com/mod/superresolution/version/hWRg19ci",
    license="GPL-3.0",
    mod_id=SUPER_RESOLUTION_MOD_ID,
    version="0.9.3-alpha.2+opengl",
)

SUNDIAL_LITE_130 = CatalogFile(
    key="sundial_lite_1.3.0",
    display_name="Sundial Lite 1.3.0",
    kind="shaderpack",
    file_name="Sundial Lite v1.3.0.zip",
    sha256="e2d3640fe77b2fff36b3996ddfdde32eda6c2fefe682204189076d131696dac7",
    size=1515790,
    url="https://cdn.modrinth.com/data/2cbOUuF5/versions/GCU8kDH0/Sundial%20Lite%20v1.3.0.zip",
    page_url="https://modrinth.com/shader/sundial-lite/version/GCU8kDH0",
    license="GPL-3.0",
)

TESTED_COMBOS: tuple[TestedCombo, ...] = (
    TestedCombo(
        id="forge_1.20.1_47.4.0",
        description="Minecraft 1.20.1 + Forge 47.4.0 + Oculus (testado no ATM9 1.1.1)",
        minecraft_version="1.20.1",
        loader="forge",
        loader_versions=("47.4.0",),
        required_mods={"oculus": "Oculus (shaders no Forge)"},
        super_resolution=SUPER_RESOLUTION_FORGE_1201,
        shaders={"sundial_lite": SUNDIAL_LITE_130},
    ),
)

_COMMON_NOTES = (
    "Na primeira abertura o Super Resolution muda earlyWindowControl para false em "
    "config/fml.toml e fecha o jogo pedindo reinício. É esperado: abra de novo.",
    "Troque o algoritmo de upscaling com o jogo fechado, no config/super_resolution/config.toml. "
    "Trocar com o mundo aberto fechou o jogo nos testes.",
    "Ative o shader no menu de shaders do Oculus/Iris depois de instalar.",
)

_VULKAN = RecommendedSetting("Inicialização do Vulkan", "ligada", "[debug] skip_init_vulkan = false")


def _nvidia_profile(gpu: GPUInfo, platform: str) -> MinecraftProfile:
    arch = nvidia_architecture(gpu.model)
    notes = list(_COMMON_NOTES)
    if arch == "ampere" and platform.startswith("win"):
        notes.append(
            "Frame Generation 2x na RTX 30 funciona com o add-on experimental (Wisteria + "
            "desbloqueio fgunlock). Ele ainda não é gerenciado por este aplicativo."
        )
    elif arch in ("ada", "blackwell"):
        notes.append(
            "Frame Generation nativo pelo Wisteria ainda não é instalado por este aplicativo "
            "(depende da compilação e da licença das DLLs da NVIDIA)."
        )
    elif arch == "turing":
        notes.append("Na RTX 20 o aplicativo instala só o upscaling (sem Frame Generation).")
    return MinecraftProfile(
        id="nvidia_dlss",
        name="NVIDIA RTX: Super Resolution + Sundial Lite com DLSS",
        status=STATUS_READY,
        summary="DLSS no modo Qualidade (1,5x). Testado numa RTX 3060 com o ATM9.",
        shader_key="sundial_lite",
        settings=(
            RecommendedSetting("Algoritmo", "DLSS", 'upscale_algo = "dlss"'),
            RecommendedSetting("Proporção", "1,5x (Qualidade)", "upscale_ratio = 1.5"),
            _VULKAN,
            RecommendedSetting("Apresentação", "Vulkan, exigida pelo Frame Generation", '[presentation] backend = "VULKAN"'),
            RecommendedSetting("Sundial Lite", "profundidade de campo desligada, Shadow distance 80 se faltar FPS"),
        ),
        notes=tuple(notes),
    )


def _fsr_settings(ratio: str, ratio_value: str) -> tuple[RecommendedSetting, ...]:
    return (
        RecommendedSetting("Algoritmo", "AMD FSR", 'upscale_algo = "fsr"'),
        RecommendedSetting("Versão do FSR", "2.3.3; compare com 3.1.4 no mesmo lugar", '[special.fsr] version = "V2"'),
        RecommendedSetting("Proporção", ratio, f"upscale_ratio = {ratio_value}"),
        _VULKAN,
    )


def select_profile(gpu: GPUInfo, platform: str) -> MinecraftProfile:
    """Pick the profile for this computer's GPU."""
    if gpu.tier != GPUTier.AMD_INTEL_GENERIC:
        return _nvidia_profile(gpu, platform)
    if is_integrated_gpu(gpu):
        return MinecraftProfile(
            id="integrated_fsr",
            name="Vídeo integrado: Super Resolution + Sundial Lite com FSR (teste)",
            status=STATUS_TESTING,
            summary=(
                "Serve para confirmar que o FSR funciona nesta máquina. O Sundial é pesado "
                "para vídeo integrado; o perfil leve (MakeUp Ultra Fast adaptado) ainda não existe."
            ),
            shader_key="sundial_lite",
            settings=_fsr_settings("2,0x (Desempenho)", "2.0"),
            notes=(
                "Meça antes sem shaders: se a GPU não estiver perto de 100%, o limite é a CPU e "
                "o upscaling não ajuda.",
                "Vídeo integrado usa a memória do sistema: dois pentes de RAM (dual channel) "
                "fazem bastante diferença.",
                *_COMMON_NOTES,
            ),
        )
    return MinecraftProfile(
        id="amd_intel_fsr",
        name="AMD / Intel dedicada: Super Resolution + Sundial Lite com FSR",
        status=STATUS_TESTING,
        summary="FSR no modo Qualidade (1,5x). XeSS só existe no Windows.",
        shader_key="sundial_lite",
        settings=_fsr_settings("1,5x (Qualidade)", "1.5"),
        notes=_COMMON_NOTES,
    )


def find_combo(minecraft_version: str | None, loader: str | None) -> TestedCombo | None:
    """Return the tested combination for this Minecraft version and loader, if any."""
    return next(
        (c for c in TESTED_COMBOS if c.minecraft_version == minecraft_version and c.loader == loader),
        None,
    )


def all_catalog_files() -> list[CatalogFile]:
    files: dict[str, CatalogFile] = {}
    for combo in TESTED_COMBOS:
        for item in (combo.super_resolution, *combo.shaders.values()):
            files.setdefault(item.key, item)
    return list(files.values())
