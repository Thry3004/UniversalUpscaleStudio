"""Cross-platform GPU auto-detection and hardware tier classification."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

# Detection runs from a windowed (console-less) build; don't flash console windows
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class GPUTier(str, Enum):
    """Hardware capability profile used for dynamic preset recommendations."""

    NVIDIA_TURING_AMPERE = "NVIDIA_TURING_AMPERE"
    NVIDIA_ADA = "NVIDIA_ADA"
    NVIDIA_BLACKWELL = "NVIDIA_BLACKWELL"
    AMD_INTEL_GENERIC = "AMD_INTEL_GENERIC"


@dataclass(frozen=True, slots=True)
class GPUInfo:
    """Normalized GPU metadata and feature support flags."""

    model: str
    vendor: str
    vram_mb: int
    driver_version: str
    tier: GPUTier
    supports_dlss_sr: bool
    supports_dlss_rr: bool
    supports_native_fg: bool
    supports_native_mfg: bool
    supports_fp8: bool
    detection_source: str

    @property
    def vram_gb(self) -> float:
        return round(self.vram_mb / 1024.0, 1) if self.vram_mb > 0 else 0.0


@dataclass(frozen=True, slots=True)
class SystemGraphicsStatus:
    """OS-level graphics stack readiness (HAGS on Windows, Vulkan/NVAPI on Linux)."""

    platform: str
    hags_enabled: bool | None
    vulkan_icd_count: int
    nvapi_ready: bool
    summary: str


_RTX_SERIES_RE = re.compile(r"\bRTX\s*(?:PRO\s*)?(\d{4})\b", re.IGNORECASE)


def classify_gpu_tier(model: str, vendor: str = "") -> GPUTier:
    """Classify a GPU into one of the four architectural tiers."""
    upper_model = (model or "").upper()
    upper_vendor = (vendor or "").upper()

    is_amd_or_intel = (
        "AMD" in upper_vendor
        or "RADEON" in upper_model
        or "INTEL" in upper_vendor
        or "ARC" in upper_model
        or "IRIS" in upper_model
        or "UHD GRAPHICS" in upper_model
    )
    if is_amd_or_intel and "NVIDIA" not in upper_model and "GEFORCE" not in upper_model:
        return GPUTier.AMD_INTEL_GENERIC

    # Workstation naming: "RTX PRO 6000 Blackwell", "RTX 2000 Ada Generation",
    # "RTX A4000" (Ampere) and "Quadro RTX 4000" (Turing) do not follow GeForce numbering.
    if "BLACKWELL" in upper_model:
        return GPUTier.NVIDIA_BLACKWELL
    if "ADA GENERATION" in upper_model or re.search(r"\bRTX\s*\d{4}\s*ADA\b", upper_model):
        return GPUTier.NVIDIA_ADA
    if ("QUADRO" in upper_model and "RTX" in upper_model) or "TITAN RTX" in upper_model:
        return GPUTier.NVIDIA_TURING_AMPERE
    if re.search(r"\bRTX\s*A\d{3,4}\b", upper_model):
        return GPUTier.NVIDIA_TURING_AMPERE

    match = _RTX_SERIES_RE.search(upper_model)
    if match:
        series_num = int(match.group(1))
        if 5000 <= series_num < 6000:
            return GPUTier.NVIDIA_BLACKWELL
        if 4000 <= series_num < 5000:
            return GPUTier.NVIDIA_ADA
        if 2000 <= series_num < 4000:
            return GPUTier.NVIDIA_TURING_AMPERE

    return GPUTier.AMD_INTEL_GENERIC


def nvidia_architecture(model: str) -> str | None:
    """Return the NVIDIA RTX architecture: `turing`, `ampere`, `ada`, `blackwell` or None.

    The `NVIDIA_TURING_AMPERE` tier groups RTX 20 and RTX 30; some features (such as
    the frame generation unlock used for Minecraft) only apply to one of them.
    """
    upper = (model or "").upper()
    tier = classify_gpu_tier(model, "NVIDIA" if "NVIDIA" in upper or "GEFORCE" in upper else "")
    if tier == GPUTier.NVIDIA_BLACKWELL:
        return "blackwell"
    if tier == GPUTier.NVIDIA_ADA:
        return "ada"
    if tier != GPUTier.NVIDIA_TURING_AMPERE:
        return None
    if re.search(r"\bRTX\s*A\d{3,4}\b", upper):
        return "ampere"
    if "QUADRO" in upper or "TITAN RTX" in upper:
        return "turing"
    match = _RTX_SERIES_RE.search(upper)
    # RTX 2050 is an Ampere chip (GA107) despite its name
    if match and (3000 <= int(match.group(1)) < 4000 or int(match.group(1)) == 2050):
        return "ampere"
    return "turing"


# Matched against the model name (WMI / NVML) and against lspci descriptions, which
# carry the chip codename, e.g. "Cezanne [Radeon Vega Series / Radeon Vega Mobile Series]".
_INTEGRATED_PATTERNS = (
    re.compile(r"\b(?:UHD|HD) GRAPHICS\b"),
    re.compile(r"\bIRIS\b"),
    re.compile(r"^INTEL(?:\(R\))? GRAPHICS$"),
    # Meteor/Lunar Lake iGPU ("Arc Graphics", "Arc 140V"); discrete cards are "Arc A770"
    re.compile(r"\bARC(?:\(TM\))? (?:GRAPHICS|\d{3}V)\b"),
    re.compile(r"\bRADEON(?:\(TM\))? GRAPHICS$"),  # Ryzen APUs
    re.compile(r"\bRADEON(?:\(TM\))? (?:RX )?(?:VEGA \d+ GRAPHICS|\d{3}M)\b"),
    re.compile(r"\bVEGA MOBILE\b"),
    re.compile(
        r"\b(?:RAVEN|PICASSO|RENOIR|LUCIENNE|CEZANNE|BARCELO|REMBRANDT|MENDOCINO|"
        r"PHOENIX|HAWK POINT|STRIX|VAN GOGH)\d*\b"
    ),
)


def is_integrated_gpu(gpu: GPUInfo) -> bool:
    """Heuristically tell whether the GPU is integrated graphics (APU / iGPU)."""
    if gpu.supports_dlss_sr:
        return False
    raw = re.sub(r"\s+", " ", gpu.model.upper()).strip()
    bare = re.sub(r"\s*\([^)]*\)$", "", re.sub(r"\s*\[[^\]]*\]", "", raw)).strip()
    if any(pattern.search(text) for pattern in _INTEGRATED_PATTERNS for text in (raw, bare)):
        return True
    # Shared-memory adapters report little dedicated VRAM
    vendor = gpu.vendor.upper()
    shared_vendor = any(name in vendor for name in ("AMD", "ADVANCED MICRO DEVICES", "INTEL"))
    return shared_vendor and 0 < gpu.vram_mb <= 1024


def build_gpu_info(
    model: str,
    vendor: str,
    vram_mb: int,
    driver_version: str,
    detection_source: str,
) -> GPUInfo:
    """Construct a GPUInfo object with derived capability flags from its tier."""
    tier = classify_gpu_tier(model, vendor)
    supports_dlss = tier in (
        GPUTier.NVIDIA_TURING_AMPERE,
        GPUTier.NVIDIA_ADA,
        GPUTier.NVIDIA_BLACKWELL,
    )
    supports_fg = tier in (GPUTier.NVIDIA_ADA, GPUTier.NVIDIA_BLACKWELL)
    supports_mfg = tier == GPUTier.NVIDIA_BLACKWELL
    supports_fp8 = tier in (GPUTier.NVIDIA_ADA, GPUTier.NVIDIA_BLACKWELL)

    return GPUInfo(
        model=model.strip() or "GPU Desconhecida",
        vendor=vendor.strip() or "Unknown",
        vram_mb=max(0, int(vram_mb)),
        driver_version=driver_version.strip() or "Desconhecido",
        tier=tier,
        supports_dlss_sr=supports_dlss,
        supports_dlss_rr=supports_dlss,
        supports_native_fg=supports_fg,
        supports_native_mfg=supports_mfg,
        supports_fp8=supports_fp8,
        detection_source=detection_source,
    )


def _gpu_priority(gpu: GPUInfo) -> tuple[bool, bool, bool, int]:
    return (gpu.supports_native_mfg, gpu.supports_native_fg, gpu.supports_dlss_sr, gpu.vram_mb)


def parse_nvidia_smi_output(output: str) -> GPUInfo | None:
    """Parse SMI CSV and prefer a supported RTX adapter over device zero."""
    candidates = []
    for line in output.strip().splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 3 or not parts[0]:
            continue
        memory = re.match(r"^\d+", parts[1])
        candidates.append(build_gpu_info(
            parts[0], "NVIDIA", int(memory[0]) if memory else 0, parts[2], "nvidia-smi"
        ))
    return max(candidates, key=_gpu_priority, default=None)


_PCI_GPU = re.compile(
    r"^(?P<address>(?:[0-9a-f]{4}:)?[0-9a-f]{2}:[0-9a-f]{2}\.[0-7])\s+"
    r"(?:VGA compatible controller|3D controller|Display controller)(?: \[[0-9a-f]{4}\])?: (?P<model>.+)$",
    re.IGNORECASE,
)
_PCI_VENDORS = {"10de": "NVIDIA", "1002": "AMD", "8086": "Intel"}


def _lspci_gpus(output: str) -> list[tuple[str, GPUInfo]]:
    candidates = []
    for line in output.splitlines():
        match = _PCI_GPU.match(line)
        if not match:
            continue
        desc = match["model"]
        pci_id = re.search(r"\[([0-9a-f]{4}):[0-9a-f]{4}\]", desc, re.IGNORECASE)
        vendor = _PCI_VENDORS.get(pci_id[1].lower(), "Unknown") if pci_id else "Unknown"
        model = re.sub(r"\s*\[[0-9a-f]{4}:[0-9a-f]{4}\]", "", desc, flags=re.IGNORECASE)
        candidates.append((
            match["address"].lower() if len(match["address"]) == 12
            else f"0000:{match['address'].lower()}",
            build_gpu_info(model, vendor, 0, "Desconhecido", "lspci"),
        ))
    return candidates


def _linux_gpu_priority(gpu: GPUInfo) -> tuple:
    # The proprietary NVIDIA driver exposes no VRAM in sysfs while APUs do, so VRAM
    # alone would pick the iGPU on hybrid laptops.
    return (not is_integrated_gpu(gpu), *_gpu_priority(gpu), gpu.vendor != "Unknown")


def parse_lspci_output(output: str) -> GPUInfo | None:
    """Parse lspci display controllers and prefer a discrete rendering adapter."""
    return max((gpu for _, gpu in _lspci_gpus(output)), key=_linux_gpu_priority, default=None)


def _probe_pynvml() -> GPUInfo | None:
    try:
        import pynvml  # type: ignore[import-not-found]
    except (ImportError, OSError):
        return None
    try:
        pynvml.nvmlInit()
    except pynvml.NVMLError:
        return None

    try:
        candidates = []
        raw_driver = pynvml.nvmlSystemGetDriverVersion()
        driver = raw_driver.decode(errors="replace") if isinstance(raw_driver, bytes) else raw_driver
        for index in range(pynvml.nvmlDeviceGetCount()):
            try:
                handle = pynvml.nvmlDeviceGetHandleByIndex(index)
                raw_name = pynvml.nvmlDeviceGetName(handle)
                name = raw_name.decode(errors="replace") if isinstance(raw_name, bytes) else raw_name
                memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
            except pynvml.NVMLError:
                continue
            candidates.append(build_gpu_info(
                name, "NVIDIA", memory.total // (1024 * 1024), driver, "pynvml"
            ))
        return max(candidates, key=_gpu_priority, default=None)
    except pynvml.NVMLError:
        return None
    finally:
        try:
            pynvml.nvmlShutdown()
        except pynvml.NVMLError:
            pass


def _probe_nvidia_smi() -> GPUInfo | None:
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return parse_nvidia_smi_output(proc.stdout)
    except Exception:
        pass
    return None


def _probe_windows_wmi() -> GPUInfo | None:
    # Try native python `wmi` package first if present
    try:
        import wmi  # type: ignore[import-not-found]

        conn = wmi.WMI()
        controllers = conn.Win32_VideoController()
        best = _select_best_windows_controller(
            [
                {
                    "Name": getattr(c, "Name", "") or "",
                    "AdapterCompatibility": getattr(c, "AdapterCompatibility", "") or "",
                    "AdapterRAM": getattr(c, "AdapterRAM", 0) or 0,
                    "DriverVersion": getattr(c, "DriverVersion", "") or "",
                }
                for c in controllers
            ]
        )
        if best:
            return best
    except Exception:
        pass

    # Fallback to PowerShell CIM query (works without external WMI package)
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterCompatibility,AdapterRAM,DriverVersion | ConvertTo-Json",
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            items = data if isinstance(data, list) else [data]
            return _select_best_windows_controller(items)
    except Exception:
        pass
    return None


_DISPLAY_CLASS_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
)


def _windows_registry_vram_bytes() -> dict[str, int]:
    """Map adapter description -> VRAM bytes from `HardwareInformation.qwMemorySize`.

    WMI `AdapterRAM` is a 32-bit field and reports at most 4 GB.
    """
    result: dict[str, int] = {}
    try:
        import winreg  # type: ignore[import-not-found]
    except ImportError:
        return result
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _DISPLAY_CLASS_KEY) as root:
            idx = 0
            while True:
                try:
                    sub_name = winreg.EnumKey(root, idx)
                except OSError:
                    break
                idx += 1
                try:
                    with winreg.OpenKey(root, sub_name) as sub:
                        desc, _ = winreg.QueryValueEx(sub, "DriverDesc")
                        size, _ = winreg.QueryValueEx(sub, "HardwareInformation.qwMemorySize")
                except OSError:
                    continue
                if isinstance(size, bytes):
                    size = int.from_bytes(size[:8], "little")
                if isinstance(size, int) and size > 0:
                    result[str(desc).strip().lower()] = size
    except OSError:
        pass
    return result


def _select_best_windows_controller(items: list[dict]) -> GPUInfo | None:
    scored: list[tuple[int, GPUInfo]] = []
    registry_vram = _windows_registry_vram_bytes()
    for item in items:
        name = str(item.get("Name") or "").strip()
        if not name:
            continue
        vendor = str(item.get("AdapterCompatibility") or "Unknown").strip()
        ram_bytes = registry_vram.get(name.lower()) or int(item.get("AdapterRAM") or 0)
        vram_mb = max(0, ram_bytes // (1024 * 1024))
        driver = str(item.get("DriverVersion") or "Desconhecido").strip()
        info = build_gpu_info(
            model=name,
            vendor=vendor,
            vram_mb=vram_mb,
            driver_version=driver,
            detection_source="wmi",
        )
        score = 0
        if info.tier != GPUTier.AMD_INTEL_GENERIC:
            score += 30
        if "AMD" in vendor.upper() or "RADEON" in name.upper() or "ARC" in name.upper():
            score += 20
        if "MICROSOFT BASIC" in name.upper():
            score -= 50
        if is_integrated_gpu(info):
            score -= 25
        score += min(10, vram_mb // 1024)
        scored.append((score, info))

    if not scored:
        return None
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1]


def _probe_linux_sysfs_and_lspci(drm_root: Path = Path("/sys/class/drm")) -> GPUInfo | None:
    pci_gpus = {}
    try:
        proc = subprocess.run(
            ["lspci", "-Dnnk"], capture_output=True, text=True, timeout=5, check=False,
            creationflags=_NO_WINDOW,
        )
        if proc.returncode == 0:
            pci_gpus = dict(_lspci_gpus(proc.stdout))
    except (OSError, subprocess.TimeoutExpired):
        pass

    for card in sorted(drm_root.glob("card[0-9]*")):
        if not re.fullmatch(r"card\d+", card.name):
            continue
        device = (card / "device").resolve()
        try:
            vendor_id = (device / "vendor").read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        pci_info = pci_gpus.get(device.name.lower())
        vendor = pci_info.vendor if pci_info else _PCI_VENDORS.get(vendor_id.removeprefix("0x"))
        if not vendor:
            continue
        memory = 0
        for filename in ("mem_info_vram_total", "lmem_total_bytes"):
            try:
                memory = int((device / filename).read_text(encoding="utf-8"))
                break
            except (OSError, ValueError):
                continue
        driver = device / "driver"
        driver_name = driver.resolve().name if driver.exists() else ""
        try:
            version = (driver / "module" / "version").read_text(encoding="utf-8").strip()
        except OSError:
            version = ""
        driver_info = " ".join(filter(None, (driver_name, version)))
        pci_gpus[device.name.lower()] = build_gpu_info(
            model=pci_info.model if pci_info else f"{vendor} GPU",
            vendor=vendor,
            vram_mb=memory // (1024 * 1024),
            driver_version=driver_info or "Desconhecido",
            detection_source="lspci+sysfs" if pci_info else "sysfs",
        )
    return max(pci_gpus.values(), key=_linux_gpu_priority, default=None)


def detect_gpu(platform_override: str | None = None) -> GPUInfo:
    """Detect the primary discrete GPU across Windows and Linux."""
    plat = (platform_override or sys.platform).lower()

    generic_nvidia = None
    for probe in (_probe_pynvml, _probe_nvidia_smi):
        result = probe()
        if result is not None and result.supports_dlss_sr:
            return result
        if generic_nvidia is None:
            generic_nvidia = result

    platform_result = _probe_windows_wmi() if plat.startswith("win") else _probe_linux_sysfs_and_lspci()
    if platform_result is not None:
        # On hybrid laptops a dedicated NVIDIA card without DLSS (e.g. GTX 1650) still beats the iGPU
        if generic_nvidia is not None and is_integrated_gpu(platform_result):
            return generic_nvidia
        return platform_result

    if generic_nvidia is not None:
        return generic_nvidia
    return build_gpu_info(
        model="GPU Genérica / Não Detectada",
        vendor="Unknown",
        vram_mb=0,
        driver_version="N/A",
        detection_source="fallback",
    )


def _hags_from_driver() -> bool | None:
    """Ask the display driver (read-only) whether HAGS is on: D3DKMT WDDM 2.7 caps, as Streamline does.

    The HwSchMode registry value is often absent (Windows default), so it cannot tell on its own.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class _Luid(ctypes.Structure):
            _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

        class _AdapterInfo(ctypes.Structure):
            _fields_ = [("hAdapter", ctypes.c_uint32), ("AdapterLuid", _Luid),
                        ("NumOfSources", wintypes.ULONG), ("bPrecisePresentRegionsPreferred", wintypes.BOOL)]

        class _EnumAdapters2(ctypes.Structure):
            _fields_ = [("NumAdapters", wintypes.ULONG), ("pAdapters", ctypes.POINTER(_AdapterInfo))]

        class _QueryAdapterInfo(ctypes.Structure):
            _fields_ = [("hAdapter", ctypes.c_uint32), ("Type", ctypes.c_int),
                        ("pPrivateDriverData", ctypes.c_void_p), ("PrivateDriverDataSize", ctypes.c_uint)]

        class _CloseAdapter(ctypes.Structure):
            _fields_ = [("hAdapter", ctypes.c_uint32)]

        gdi32 = ctypes.WinDLL("gdi32")
        enum = _EnumAdapters2()
        if gdi32.D3DKMTEnumAdapters2(ctypes.byref(enum)) != 0 or not enum.NumAdapters:
            return None
        adapters = (_AdapterInfo * enum.NumAdapters)()
        enum.pAdapters = adapters
        if gdi32.D3DKMTEnumAdapters2(ctypes.byref(enum)) != 0:
            return None
        kmtqaitype_wddm_2_7_caps = 70
        states: list[bool] = []
        for adapter in adapters[: enum.NumAdapters]:
            caps = ctypes.c_uint32(0)
            query = _QueryAdapterInfo(adapter.hAdapter, kmtqaitype_wddm_2_7_caps,
                                      ctypes.cast(ctypes.byref(caps), ctypes.c_void_p), ctypes.sizeof(caps))
            try:
                if gdi32.D3DKMTQueryAdapterInfo(ctypes.byref(query)) == 0 and caps.value & 0x1:
                    states.append(bool(caps.value & 0x2))  # HwSchSupported / HwSchEnabled
            finally:
                gdi32.D3DKMTCloseAdapter(ctypes.byref(_CloseAdapter(adapter.hAdapter)))
        return any(states) if states else None
    except (OSError, AttributeError, ValueError):
        return None


def detect_system_graphics_status(
    platform_override: str | None = None,
    gpu: GPUInfo | None = None,
) -> SystemGraphicsStatus:
    """Inspect Windows HAGS registry flag or Linux Vulkan/NVAPI readiness."""
    plat = (platform_override or sys.platform).lower()
    gpu_info = gpu or detect_gpu(platform_override=plat)

    if plat.startswith("win"):
        hags_enabled: bool | None = None
        try:
            import winreg  # type: ignore[import-not-found]

            key_path = r"SYSTEM\CurrentControlSet\Control\GraphicsDrivers"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                val, _ = winreg.QueryValueEx(key, "HwSchMode")
                hags_enabled = {1: False, 2: True}.get(int(val))
        except Exception:
            hags_enabled = None
        from_driver = _hags_from_driver() if plat == sys.platform.lower() else None
        if from_driver is not None:
            hags_enabled = from_driver

        if hags_enabled is True:
            summary = "HAGS: Ativo"
        elif hags_enabled is False:
            summary = "HAGS: Desativado (recomendado ativar para FG)"
        else:
            summary = "HAGS: Status indisponível"

        return SystemGraphicsStatus(
            platform="windows",
            hags_enabled=hags_enabled,
            vulkan_icd_count=0,
            nvapi_ready=gpu_info.supports_dlss_sr,
            summary=summary,
        )

    # Linux / CachyOS
    icd_dirs = (Path("/etc/vulkan/icd.d"), Path("/usr/share/vulkan/icd.d"))
    icds = {icd.name for directory in icd_dirs for icd in directory.glob("*.json")}
    nv_icd = any("nvidia" in name.lower() for name in icds)
    nvapi_ready = gpu_info.supports_dlss_sr and nv_icd
    nvapi_status = "Vulkan NVIDIA detectado" if nvapi_ready else "Vulkan NVIDIA não confirmado"
    summary = f"Vulkan ICDs: {len(icds)} | {nvapi_status}"
    return SystemGraphicsStatus(
        platform="linux",
        hags_enabled=None,
        vulkan_icd_count=len(icds),
        nvapi_ready=nvapi_ready,
        summary=summary,
    )
