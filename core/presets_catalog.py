"""Catalog of DLSS Super Resolution, Ray Reconstruction, and Frame Generation presets."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from core.gpu_detector import GPUTier


@dataclass(frozen=True, slots=True)
class PresetRecommendation:
    """Dynamic GPU-specific recommendation metadata."""

    status: str  # "recommended" | "compatible" | "caution" | "unsupported"
    badge: str
    mensagem: str


@dataclass(frozen=True, slots=True)
class PresetItem:
    """Single upscaling, ray reconstruction, or frame generation preset."""

    id: str
    nome: str
    categoria: str  # "dlss_sr" | "ray_recon" | "frame_gen"
    arquitetura: str
    impacto_performance: str
    descricao_tecnica: str
    drs_value: str | None
    drs_name: str | None
    optiscaler_value: str | None
    requires_nvidia: bool
    requires_native_fg: bool
    _recommender: Callable[[GPUTier], PresetRecommendation]

    def recomendacao_dinamica(self, gpu_tier: GPUTier) -> PresetRecommendation:
        """Return a tailored recommendation for the given GPU hardware tier."""
        return self._recommender(gpu_tier)


def _rec_dlss_sr_default(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="compatible",
            badge="Padrão / OptiScaler",
            mensagem="Em GPUs AMD/Intel, os presets DLSS nativos não se aplicam; o OptiScaler traduz chamadas para FSR 3.1 ou XeSS.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Original do Jogo",
        mensagem="Mantém o preset definido pelos desenvolvedores na DLL original do jogo, sem override de driver.",
    )


def _rec_dlss_sr_e(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Presets internos de DLSS exigem GPU NVIDIA RTX. Em AMD/Intel use OptiScaler (FSR 3.1 / XeSS).",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="compatible",
            badge="Leve (CNN)",
            mensagem="Excelente alternativa de baixíssimo custo em RTX 20/30 se modelos Transformer causarem cintilação em algum título.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Legado Estável",
        mensagem="Sua GPU tem folga para modelos Transformer (K/M/L); use o Preset E apenas se preferir suavidade CNN clássica.",
    )


def _rec_dlss_sr_f(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Preset exclusivo de GPUs NVIDIA RTX. Para anti-aliasing em AMD/Intel, use FSR Native AA via OptiScaler.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Ideal p/ DLAA",
        mensagem="Indicada especificamente para uso com DLAA em 1080p/1440p quando se busca suavização temporal limpa sem serrilhados.",
    )


def _rec_dlss_sr_j(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Vision Transformer exclusivo de Tensor Cores NVIDIA RTX.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Transformer v1",
        mensagem="Grande salto de nitidez sobre CNN, mas o Preset K refinou sua estabilidade temporal mantendo custo semelhante.",
    )


def _rec_dlss_sr_k(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Exige GPU NVIDIA RTX. Em GPUs AMD Radeon / Intel Arc, utilize FSR 3.1 ou XeSS via OptiScaler.",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="recommended",
            badge="Recomendado (Padrão Ouro)",
            mensagem="Melhor escolha para RTX 20 e RTX 30 (ex.: RTX 3060): entrega nitidez Transformer superior em vegetação, cabelos e grades sem o peso extra de FP8 dos presets M/L.",
        )
    return PresetRecommendation(
        status="recommended",
        badge="Recomendado (Equilibrado)",
        mensagem="Excelente equilíbrio entre fidelidade Transformer e máximo FPS na sua GPU RTX 40/50.",
    )


def _rec_dlss_sr_m(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Exige Tensor Cores NVIDIA RTX com suporte a Transformer DLSS 4.5.",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="caution",
            badge="Atenção (Sem FP8)",
            mensagem="RTX 20/30 não possuem aceleração FP8 nativa: o Preset M consome mais FPS que o Preset K. Prefira o Preset K, ou use M apenas se tiver margem de GPU.",
        )
    return PresetRecommendation(
        status="recommended",
        badge="Recomendado (FP8 Nativo)",
        mensagem="Sua GPU possui suporte nativo a FP8; excelente reconstrução no modo Desempenho com baixo impacto.",
    )


def _rec_dlss_sr_l(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Exige GPU NVIDIA RTX.",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="caution",
            badge="Alto Custo (Sem FP8)",
            mensagem="Modelo pesado em Tensor Cores sem FP8 (RTX 20/30). Pode causar perda perceptível de FPS; o Preset K é mais indicado.",
        )
    if tier == GPUTier.NVIDIA_ADA:
        return PresetRecommendation(
            status="compatible",
            badge="Ultra Fidelidade",
            mensagem="Ótima qualidade em 4K e modo Desempenho, especialmente em RTX 4080/4090 com folga térmica e de FP8.",
        )
    return PresetRecommendation(
        status="recommended",
        badge="Recomendado (Blackwell)",
        mensagem="Totalmente acelerado em hardware na série RTX 50 (FP4/FP8), entregando máxima definição 4K com impacto mínimo.",
    )


def _rec_rr_default(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="compatible",
            badge="Denoiser Nativo",
            mensagem="Mantém o denoiser padrão do jogo (Ray Reconstruction da NVIDIA não é suportado em GPUs AMD/Intel).",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Padrão do Jogo",
        mensagem="Mantém o denoiser original do jogo ou Ray Reconstruction desativado conforme configuração nativa.",
    )


def _rec_rr_abc(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Ray Reconstruction exige Tensor Cores NVIDIA RTX.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="CNN Legado",
        mensagem="Menor custo computacional para Ray Tracing leve, porém com possíveis rastros em reflexos rápidos.",
    )


def _rec_rr_d(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Ray Reconstruction exige Tensor Cores NVIDIA RTX.",
        )
    if tier in (GPUTier.NVIDIA_TURING_AMPERE, GPUTier.NVIDIA_ADA):
        return PresetRecommendation(
            status="recommended",
            badge="Recomendado (RT)",
            mensagem="Ideal para RTX 30 e RTX 40 com Ray Tracing: reduz ruído e borrões em reflexos e sombras sem o peso máximo do Preset F.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Transformer v1 RR",
        mensagem="Boa opção leve de Ray Reconstruction; na RTX 50 você também pode usar o Preset F sem perda expressiva.",
    )


def _rec_rr_e(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Ray Reconstruction exige GPU NVIDIA RTX.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Cenas Escuras",
        mensagem="Bom ajuste temporal para ambientes escuros com iluminação global dinâmica.",
    )


def _rec_rr_f(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA",
            mensagem="Ray Reconstruction exige GPU NVIDIA RTX.",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="caution",
            badge="Pesado p/ Path Tracing",
            mensagem="Excelente qualidade, mas pesado em RTX 20/30. Para Ray Tracing comum prefira o Preset D.",
        )
    return PresetRecommendation(
        status="recommended",
        badge="Recomendado (Path Tracing)",
        mensagem="Melhor escolha para Path Tracing e Ray Tracing pesado (ex.: Cyberpunk 2077, Alan Wake 2) em RTX 40/50.",
    )


def _rec_fg_none(tier: GPUTier) -> PresetRecommendation:
    return PresetRecommendation(
        status="compatible",
        badge="Menor Latência",
        mensagem="Desativa geração de quadros e garante o menor input lag possível em jogos competitivos.",
    )


def _rec_fg_fsr3_nukem(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="recommended",
            badge="Recomendado (RTX 20/30)",
            mensagem="Ideal para RTX 20 e RTX 30 em jogos DX12 que já possuem opção de DLSS FG no menu (ex.: The Witcher 3): substitui o backend por FSR 3 usando vetores de movimento nativos.",
        )
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="caution",
            badge="Preferir OptiScaler",
            mensagem="O dlssg-to-fsr3 depende de assinatura NVAPI/DLSSG; em GPUs AMD/Intel o OptiScaler (FSR 3.1 Universal) é mais confiável.",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Alternativa FSR 3",
        mensagem="Sua GPU já suporta DLSS Frame Generation nativo, que oferece menor artefato de HUD que mods FSR 3.",
    )


def _rec_fg_fsr31_optiscaler(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="recommended",
            badge="Recomendado (Universal)",
            mensagem="Solução principal para AMD Radeon e Intel Arc: injeta FSR 3.1 Frame Generation e traduz chamadas DLSS 2 / FSR 2 / XeSS.",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="recommended",
            badge="Recomendado (Sem FG no Menu)",
            mensagem="Perfeito para RTX 20/30 em jogos que só têm DLSS 2, FSR 2 ou XeSS (sem opção nativa de Frame Generation no menu).",
        )
    return PresetRecommendation(
        status="compatible",
        badge="Universal (Jogos sem FG)",
        mensagem="Útil mesmo em RTX 40/50 quando o jogo não oferece Frame Generation nativo da NVIDIA.",
    )


def _rec_fg_dlss_sm86(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="recommended",
            badge="FG NVIDIA real (RTX 20/30)",
            mensagem="FG da NVIDIA (2x a 4x) em jogos DX12 com DLSS FG. Driver R580+.",
        )
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Exclusivo NVIDIA RTX 20/30",
            mensagem="O dlssg_for_sm86 roda o DLSS FG da NVIDIA via CUDA: não funciona em GPUs AMD/Intel. Use FSR 3.1 (OptiScaler).",
        )
    return PresetRecommendation(
        status="unsupported",
        badge="Desnecessário (RTX 40/50)",
        mensagem="Sua GPU já tem DLSS Frame Generation nativo: use 'Nativo NVIDIA DLSS FG / MFG'.",
    )


def _rec_fg_native_dlss(tier: GPUTier) -> PresetRecommendation:
    if tier == GPUTier.AMD_INTEL_GENERIC:
        return PresetRecommendation(
            status="unsupported",
            badge="Bloqueado (Requer RTX 40/50)",
            mensagem="DLSS Frame Generation nativo é exclusivo de hardware NVIDIA RTX 40/50. Use FSR 3.1 Universal via OptiScaler.",
        )
    if tier == GPUTier.NVIDIA_TURING_AMPERE:
        return PresetRecommendation(
            status="unsupported",
            badge="Indisponível na RTX 20/30",
            mensagem="RTX 20 e RTX 30 não possuem hardware Optical Flow / Flip Metering para DLSS FG nativo. Use FSR 3 (dlssg-to-fsr3) ou FSR 3.1 (OptiScaler).",
        )
    if tier == GPUTier.NVIDIA_ADA:
        return PresetRecommendation(
            status="recommended",
            badge="Recomendado (DLSS FG 2x)",
            mensagem="Usa o acelerador de hardware dedicado da série RTX 40 para Frame Generation 2x nativo com mínima perda de qualidade.",
        )
    return PresetRecommendation(
        status="recommended",
        badge="Recomendado (DLSS MFG 4x/6x)",
        mensagem="Usa o hardware Blackwell da série RTX 50 para Multi Frame Generation (até 4x/6x) com baixíssima latência.",
    )


DLSS_SR_PRESETS: tuple[PresetItem, ...] = (
    PresetItem(
        id="default",
        nome="Padrão do Jogo (Sem Override)",
        categoria="dlss_sr",
        arquitetura="Original da DLL do Jogo",
        impacto_performance="Neutro (0%)",
        descricao_tecnica="Mantém o preset embutido na DLL `nvngx_dlss.dll` do próprio jogo sem forçar override via driver ou arquivo `.ini`.",
        drs_value=None,
        drs_name=None,
        optiscaler_value="auto",
        requires_nvidia=False,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_default,
    ),
    PresetItem(
        id="E",
        nome="Preset E (CNN Legado Estável — DLSS 3.7)",
        categoria="dlss_sr",
        arquitetura="CNN (Convolutional Neural Network — DLSS 3.7)",
        impacto_performance="Muito Baixo",
        descricao_tecnica="Rede convolucional clássica e madura. Custo computacional muito baixo em GPUs antigas, porém com maior desfoque em movimento e ghosting em comparação aos modelos Transformer.",
        drs_value="0x00000005",
        drs_name="E",
        optiscaler_value="E",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_e,
    ),
    PresetItem(
        id="F",
        nome="Preset F (CNN Suave / DLAA)",
        categoria="dlss_sr",
        arquitetura="CNN (Convolutional Neural Network — Focado em DLAA)",
        impacto_performance="Baixo",
        descricao_tecnica="Modelo convolucional calibrado para suavização temporal limpa em resolução nativa (DLAA), reduzindo serrilhado fino sem introduzir nitidez artificial excessiva.",
        drs_value="0x00000006",
        drs_name="F",
        optiscaler_value="F",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_f,
    ),
    PresetItem(
        id="J",
        nome="Preset J (Transformer 1ª Geração v1 — DLSS 4.0)",
        categoria="dlss_sr",
        arquitetura="Vision Transformer v1 (DLSS 4.0)",
        impacto_performance="Baixo a Moderado",
        descricao_tecnica="Primeira versão do modelo Vision Transformer da NVIDIA, oferecendo grande salto de nitidez e reconstrução de detalhes finos sobre os modelos CNN.",
        drs_value="0x0000000A",
        drs_name="J",
        optiscaler_value="J",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_j,
    ),
    PresetItem(
        id="K",
        nome="Preset K (Transformer 1ª Geração Refinado — DLSS 4.0)",
        categoria="dlss_sr",
        arquitetura="Vision Transformer v1 Refinado (DLSS 4.0)",
        impacto_performance="Baixo a Moderado (Equilibrado)",
        descricao_tecnica="Refinamento temporal do Vision Transformer v1. Entrega nitidez superior em vegetação, cabelos, grades e fios elétricos mantendo custo de GPU equilibrado.",
        drs_value="0x0000000B",
        drs_name="K",
        optiscaler_value="K",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_k,
    ),
    PresetItem(
        id="M",
        nome="Preset M (Transformer 2ª Geração — DLSS 4.5 Performance)",
        categoria="dlss_sr",
        arquitetura="Vision Transformer 2ª Geração (DLSS 4.5 — FP8)",
        impacto_performance="Moderado (Alto em RTX 20/30 sem FP8)",
        descricao_tecnica="Transformer de 2ª geração otimizado para reconstrução a partir de resoluções internas menores (modo Desempenho). Requer aceleração FP8 para máxima eficiência.",
        drs_value="0x0000000D",
        drs_name="M",
        optiscaler_value="M",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_m,
    ),
    PresetItem(
        id="L",
        nome="Preset L (Transformer 2ª Geração — DLSS 4.5 Ultra Fidelidade)",
        categoria="dlss_sr",
        arquitetura="Vision Transformer 2ª Geração Ultra (DLSS 4.5 — FP8/FP4)",
        impacto_performance="Alto em RTX 20/30 | Baixo em RTX 4080+/50",
        descricao_tecnica="Modelo Transformer de máxima fidelidade para 4K e modos Desempenho exigentes, preservando microtexturas e estabilidade em movimento rápido.",
        drs_value="0x0000000C",
        drs_name="L",
        optiscaler_value="L",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_dlss_sr_l,
    ),
)


RAY_RECONSTRUCTION_PRESETS: tuple[PresetItem, ...] = (
    PresetItem(
        id="default",
        nome="Padrão do Jogo / Desativado",
        categoria="ray_recon",
        arquitetura="Denoiser Nativo do Jogo",
        impacto_performance="Neutro (0%)",
        descricao_tecnica="Mantém o denoiser tradicional do motor gráfico ou o perfil padrão de Ray Reconstruction definido pelo jogo.",
        drs_value=None,
        drs_name=None,
        optiscaler_value="auto",
        requires_nvidia=False,
        requires_native_fg=False,
        _recommender=_rec_rr_default,
    ),
    PresetItem(
        id="ABC",
        nome="Preset A / B / C (CNN Legado — DLSS 3.5)",
        categoria="ray_recon",
        arquitetura="CNN Denoiser (DLSS 3.5)",
        impacto_performance="Baixo",
        descricao_tecnica="Primeiros denoisers neurais convolucionais da NVIDIA. Peso reduzido, porém sujeito a rastros e efervescência em reflexos rápidos.",
        drs_value="0x00000001",
        drs_name="A/B/C",
        optiscaler_value="A",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_rr_abc,
    ),
    PresetItem(
        id="D",
        nome="Preset D (Transformer 1ª Geração — DLSS 4.0 RR)",
        categoria="ray_recon",
        arquitetura="Vision Transformer v1 Denoiser (DLSS 4.0 RR)",
        impacto_performance="Moderado",
        descricao_tecnica="Substitui o denoiser CNN por Transformer de 1ª geração, reduzindo drasticamente borrões e ruído temporal em reflexos e sombras com Ray Tracing.",
        drs_value="0x00000004",
        drs_name="D",
        optiscaler_value="D",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_rr_d,
    ),
    PresetItem(
        id="E",
        nome="Preset E (Transformer Intermediário)",
        categoria="ray_recon",
        arquitetura="Vision Transformer Intermediário (DLSS RR)",
        impacto_performance="Moderado",
        descricao_tecnica="Ajuste temporal intermediário focado em cenas escuras e ambientes internos com iluminação global dinâmica.",
        drs_value="0x00000005",
        drs_name="E",
        optiscaler_value="E",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_rr_e,
    ),
    PresetItem(
        id="F",
        nome="Preset F (Transformer 2ª Geração — DLSS 4.5 RR)",
        categoria="ray_recon",
        arquitetura="Vision Transformer 2ª Geração Denoiser (DLSS 4.5 RR)",
        impacto_performance="Alto (Recomendado em RTX 40/50)",
        descricao_tecnica="Modelo avançado de reconstrução de raios para Path Tracing e Ray Tracing pesado (ex.: Cyberpunk 2077, Alan Wake 2), mantendo nitidez em superfícies reflexivas.",
        drs_value="0x00000006",
        drs_name="F",
        optiscaler_value="F",
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_rr_f,
    ),
)


FRAME_GENERATION_PRESETS: tuple[PresetItem, ...] = (
    PresetItem(
        id="none",
        nome="Sem override de Frame Generation",
        categoria="frame_gen",
        arquitetura="Configuração nativa do jogo",
        impacto_performance="Depende da configuração de Frame Generation no jogo",
        descricao_tecnica="Não aplica um override de Frame Generation. Desative a opção no menu do jogo para rodar sem quadros interpolados.",
        drs_value=None,
        drs_name=None,
        optiscaler_value="none",
        requires_nvidia=False,
        requires_native_fg=False,
        _recommender=_rec_fg_none,
    ),
    PresetItem(
        id="fsr3_nukem",
        nome="FSR 3 FG (dlssg-to-fsr3 — Nukem9)",
        categoria="frame_gen",
        arquitetura="AMD FSR 3 Frame Generation via Hook DLSSG",
        impacto_performance="Depende da taxa de quadros base e da compatibilidade com DLSS FG e DX12",
        descricao_tecnica="Substitui o backend do DLSS Frame Generation pelo AMD FSR 3 aproveitando os vetores de movimento e profundidade nativos do jogo.",
        drs_value=None,
        drs_name=None,
        optiscaler_value="nukem",
        requires_nvidia=False,
        requires_native_fg=False,
        _recommender=_rec_fg_fsr3_nukem,
    ),
    PresetItem(
        id="fsr31_optiscaler",
        nome="FSR 3.1 FG (OptiScaler)",
        categoria="frame_gen",
        arquitetura="OptiScaler Bridge + AMD FSR 3.1 Frame Generation",
        impacto_performance="Varia conforme a taxa de quadros base e o custo de interpolação",
        descricao_tecnica="Usa o OptiScaler para gerar quadros em jogos DX12 compatíveis. A disponibilidade depende da integração de upscaling do jogo e da versão do mod.",
        drs_value=None,
        drs_name=None,
        optiscaler_value="fsr31",
        requires_nvidia=False,
        requires_native_fg=False,
        _recommender=_rec_fg_fsr31_optiscaler,
    ),
    PresetItem(
        id="dlss_fg_sm86",
        nome="DLSS FG NVIDIA desbloqueado (dlssg_for_sm86 — RTX 20/30)",
        categoria="frame_gen",
        arquitetura="nvngx_dlssg 310.9.16 oficial + kernels CUDA SM75/SM86",
        impacto_performance="2x, 3x ou 4x; multiplicadores altos pedem FPS base alto",
        descricao_tecnica="Proxy version.dll que libera o DLSS FG da NVIDIA. Só DX12; nunca em jogos online.",
        drs_value=None,
        drs_name=None,
        optiscaler_value=None,
        requires_nvidia=True,
        requires_native_fg=False,
        _recommender=_rec_fg_dlss_sm86,
    ),
    PresetItem(
        id="native_dlss_fg",
        nome="Nativo NVIDIA DLSS FG / MFG",
        categoria="frame_gen",
        arquitetura="Hardware Optical Flow / Flip Metering (RTX 40 2x / RTX 50 4x-6x)",
        impacto_performance="Depende do multiplicador disponível e da taxa de quadros base",
        descricao_tecnica="Utiliza o hardware dedicado das séries RTX 40 (Frame Generation 2x) e RTX 50 (Multi Frame Generation até 4x/6x). O override força a DLL/modelo mais recente de DLSS FG via driver; o FG em si é ativado no menu do jogo.",
        drs_value="0x00000001",
        drs_name="NATIVE_FG",
        optiscaler_value="native",
        requires_nvidia=True,
        requires_native_fg=True,
        _recommender=_rec_fg_native_dlss,
    ),
)


_CATEGORY_MAP: dict[str, tuple[PresetItem, ...]] = {
    "dlss_sr": DLSS_SR_PRESETS,
    "ray_recon": RAY_RECONSTRUCTION_PRESETS,
    "frame_gen": FRAME_GENERATION_PRESETS,
}


def get_presets_by_category(category: str) -> tuple[PresetItem, ...]:
    """Return all presets for `dlss_sr`, `ray_recon`, or `frame_gen`."""
    if category not in _CATEGORY_MAP:
        raise KeyError(f"Unknown preset category: {category}")
    return _CATEGORY_MAP[category]


def get_preset(category: str, preset_id: str) -> PresetItem:
    """Lookup a single preset by category and id."""
    for item in get_presets_by_category(category):
        if item.id == preset_id:
            return item
    raise KeyError(f"Unknown preset '{preset_id}' in category '{category}'")


def get_recommended_profile(gpu_tier: GPUTier) -> dict[str, str]:
    """Return the ideal `(dlss_sr, frame_gen, ray_recon)` IDs for a GPU tier."""
    if gpu_tier == GPUTier.NVIDIA_TURING_AMPERE:
        return {
            "dlss_sr": "K",
            "frame_gen": "fsr3_nukem",
            "ray_recon": "D",
        }
    if gpu_tier == GPUTier.NVIDIA_ADA:
        return {
            "dlss_sr": "K",
            "frame_gen": "native_dlss_fg",
            "ray_recon": "F",
        }
    if gpu_tier == GPUTier.NVIDIA_BLACKWELL:
        return {
            "dlss_sr": "L",
            "frame_gen": "native_dlss_fg",
            "ray_recon": "F",
        }
    return {
        "dlss_sr": "default",
        "frame_gen": "fsr31_optiscaler",
        "ray_recon": "default",
    }
