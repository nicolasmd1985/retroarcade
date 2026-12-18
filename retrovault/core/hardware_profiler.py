"""Cross-platform OS & hardware detection (Linux / Windows / macOS) with adaptive graphics profiles."""

from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

logger = logging.getLogger("retrovault.hardware")


class OSType(str, Enum):
    LINUX = "linux"
    WINDOWS = "windows"
    MACOS = "macos"


class PerformanceTier(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


VALID_PROFILE_MODES = ("auto", "low", "medium", "high")


@dataclass(frozen=True)
class HardwareInfo:
    """Detected host platform and GPU/CPU/RAM capabilities."""

    os_type: OSType
    arch: str  # "x86_64" or "arm64"
    cpu_name: str
    cpu_threads: int
    ram_gb: float
    gpu_name: str
    has_vulkan: bool
    is_apple_silicon: bool = False

    @property
    def short_summary(self) -> str:
        os_lbl = {OSType.LINUX: "Linux", OSType.WINDOWS: "Windows", OSType.MACOS: "macOS"}[
            self.os_type
        ]
        ram_str = f"{self.ram_gb:.0f} GB RAM" if self.ram_gb > 0 else "RAM N/D"
        return f"{os_lbl} ({self.arch}) · {self.gpu_name} · {self.cpu_threads} hilos · {ram_str}"


@dataclass(frozen=True)
class GraphicsProfile:
    """Computed optimal graphics & driver profile across RetroArch, Dolphin, PCSX2, and xemu."""

    tier: PerformanceTier
    mode_requested: str
    label: str
    allow_vulkan: bool
    internal_scale: int  # 1, 2, or 3
    anisotropy: int  # 0, 4, or 8
    retroarch_video_driver: str  # glcore | gl | vulkan | d3d11 | metal
    retroarch_audio_driver: str  # pulse | wasapi | coreaudio
    retroarch_input_driver: str  # udev | dinput | cocoa
    retroarch_joypad_driver: str  # sdl2
    dolphin_gfx_backend: str  # OGL | Vulkan | D3D | Metal
    pcsx2_renderer: int  # 12=OpenGL, 13=D3D12, 14=Vulkan, 17=Metal
    xemu_renderer: str  # OPENGL | VULKAN


def detect_os(platform_str: str | None = None) -> OSType:
    plat = (platform_str or sys.platform).lower()
    if plat.startswith("win"):
        return OSType.WINDOWS
    if plat == "darwin":
        return OSType.MACOS
    return OSType.LINUX


def detect_arch(machine_str: str | None = None) -> str:
    mach = (machine_str or platform.machine()).lower()
    if mach in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


def _run_probe(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def _detect_ram_gb(os_type: OSType) -> float:
    try:
        if os_type == OSType.LINUX:
            meminfo = Path("/proc/meminfo")
            if meminfo.is_file():
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("MemTotal:"):
                        kb = int(line.split()[1])
                        return round(kb / (1024 * 1024), 1)
        elif os_type == OSType.MACOS:
            out = _run_probe(["sysctl", "-n", "hw.memsize"])
            if out.isdigit():
                return round(int(out) / (1024**3), 1)
        elif os_type == OSType.WINDOWS:
            out = _run_probe(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory",
                ]
            )
            if out.isdigit():
                return round(int(out) / (1024**3), 1)
    except Exception:
        pass
    return 0.0


def _detect_cpu_name(os_type: OSType) -> str:
    if os_type == OSType.LINUX:
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    elif os_type == OSType.MACOS:
        out = _run_probe(["sysctl", "-n", "machdep.cpu.brand_string"])
        if out:
            return out
    elif os_type == OSType.WINDOWS:
        out = _run_probe(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name)",
            ]
        )
        if out:
            return out
    return platform.processor() or "CPU genérica"


def _detect_gpu_and_vulkan(os_type: OSType) -> tuple[str, bool]:
    gpu_name = "GPU genérica"
    has_vulkan = False

    if os_type == OSType.LINUX:
        if shutil.which("glxinfo"):
            out = _run_probe(["glxinfo", "-B"])
            for line in out.splitlines():
                if "device:" in line.lower() or "opengl renderer string:" in line.lower():
                    gpu_name = line.split(":", 1)[1].strip()
                    break
        if gpu_name == "GPU genérica" and shutil.which("lspci"):
            out = _run_probe(["lspci"])
            for line in out.splitlines():
                if "VGA compatible controller" in line or "3D controller" in line:
                    gpu_name = line.split(":", 2)[-1].strip()
                    break
        if shutil.which("vulkaninfo"):
            vk = _run_probe(["vulkaninfo", "--summary"])
            if "deviceName" in vk and "llvmpipe" not in vk.lower():
                has_vulkan = True

    elif os_type == OSType.WINDOWS:
        out = _run_probe(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name) -join '; '",
            ]
        )
        if out:
            # If laptop has dual GPU (integrated + discrete), prefer the discrete NVIDIA/AMD/Arc adapter
            adapters = [a.strip() for a in out.split(";") if a.strip()]
            discrete = [
                a
                for a in adapters
                if any(k in a.lower() for k in ("nvidia", "geforce", "rtx", "gtx", "radeon rx", "arc"))
            ]
            gpu_name = discrete[0] if discrete else adapters[0]
        # Modern Windows 10/11 discrete/modern GPUs ship vulkan-1.dll
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        has_vulkan = (system_root / "System32" / "vulkan-1.dll").is_file()

    elif os_type == OSType.MACOS:
        out = _run_probe(["system_profiler", "SPDisplaysDataType"])
        for line in out.splitlines():
            if "chipset model:" in line.lower():
                gpu_name = line.split(":", 1)[1].strip()
                break
        has_vulkan = True  # macOS uses native Metal (and MoltenVK where applicable)

    return gpu_name, has_vulkan


_LEGACY_GPU_RE = re.compile(
    r"(?:intel.*(?:hd\s*graphics\s*[23456]\d{2,3}|uhd\s*graphics\s*6\d{2}|gma|haswell|broadwell|"
    r"ivybridge|sandybridge|bay\s*trail|braswell|cherryview))|"
    r"(?:llvmpipe|softpipe|swrast|microsoft\s+basic\s+render|virgl|vmware|virtualbox)",
    re.IGNORECASE,
)

_HIGH_GPU_RE = re.compile(
    r"(?:rtx\s*(?:20[6789]0|30[56789]0|40[56789]0|50[56789]0))|"
    r"(?:gtx\s*(?:10[78]0|1660))|"
    r"(?:radeon\s*rx\s*(?:5[67]00|6[6789]\d{2}|7[6789]\d{2}|90[67]0))|"
    r"(?:intel.*arc\s*(?:a7[57]0|b5[78]0))|"
    r"(?:apple\s*m[1-9]\s*(?:pro|max|ultra))|"
    r"(?:apple\s*m[3-9]\b)",
    re.IGNORECASE,
)

_MEDIUM_GPU_RE = re.compile(
    r"(?:rtx\s*2050|gtx\s*(?:9[5678]0|10[56]0|1650)|mx\s*(?:1[135]0|2[35]0|3[35]0|450|550))|"
    r"(?:radeon(?:\(tm\)|™)?\s*(?:rx\s*(?:4[678]0|5[56789]0|6[45]00)|vega|680m|760m|780m|880m|890m))|"
    r"(?:iris(?:\(r\)|®)?\s*(?:xe|plus)|intel.*arc)|"
    r"(?:apple\s*m[12]\b)",
    re.IGNORECASE,
)


def classify_hardware(info: HardwareInfo) -> tuple[PerformanceTier, bool]:
    """Classify detected hardware into (PerformanceTier, allow_vulkan)."""
    gpu = info.gpu_name.strip()

    # Strict safety guard: legacy Intel integrated (HD 4400 Haswell, etc.) & software renderers NEVER use Vulkan
    if _LEGACY_GPU_RE.search(gpu):
        return PerformanceTier.LOW, False

    if info.is_apple_silicon or gpu.lower().startswith("apple m"):
        if _HIGH_GPU_RE.search(gpu):
            return PerformanceTier.HIGH, True
        return PerformanceTier.MEDIUM, True

    if _HIGH_GPU_RE.search(gpu) and info.cpu_threads >= 4 and (info.ram_gb == 0 or info.ram_gb >= 8.0):
        return PerformanceTier.HIGH, info.has_vulkan

    if _MEDIUM_GPU_RE.search(gpu) and info.cpu_threads >= 4:
        return PerformanceTier.MEDIUM, info.has_vulkan

    # Conservative fallback for unknown / low-spec GPUs
    return PerformanceTier.LOW, False


def build_graphics_profile(
    info: HardwareInfo,
    mode: str = "auto",
    use_gl_fallback: bool = False,
) -> GraphicsProfile:
    """Compute exact per-emulator graphics settings for the target OS, GPU, and user profile mode."""
    normalized_mode = mode.lower().strip() if mode else "auto"
    if normalized_mode not in VALID_PROFILE_MODES:
        normalized_mode = "auto"

    detected_tier, detected_vulkan = classify_hardware(info)
    if normalized_mode == "auto":
        tier = detected_tier
        allow_vulkan = detected_vulkan
    else:
        tier = PerformanceTier(normalized_mode)
        # Never force Vulkan on known broken legacy Intel integrated GPUs even if user bumps tier
        if _LEGACY_GPU_RE.search(info.gpu_name):
            allow_vulkan = False
        else:
            allow_vulkan = (tier != PerformanceTier.LOW) and info.has_vulkan

    scale = {PerformanceTier.LOW: 1, PerformanceTier.MEDIUM: 2, PerformanceTier.HIGH: 3}[tier]
    aniso = {PerformanceTier.LOW: 0, PerformanceTier.MEDIUM: 4, PerformanceTier.HIGH: 8}[tier]

    if info.os_type == OSType.MACOS:
        ra_audio = "coreaudio"
        ra_input = "cocoa"
        ra_joypad = "sdl2"
        if use_gl_fallback:
            ra_video = "gl"
            dolphin_backend = "OGL"
            pcsx2_renderer = 12  # OpenGL
            xemu_renderer = "OPENGL"
        elif tier == PerformanceTier.LOW:
            # macOS deprecated OpenGL 4.1 lags severely in Retina fullscreen; Metal works on all macOS 10.14+ Macs
            ra_video = "metal"
            dolphin_backend = "Metal"
            pcsx2_renderer = 17  # Metal
            xemu_renderer = "OPENGL"
        else:
            ra_video = "metal"
            dolphin_backend = "Metal"
            pcsx2_renderer = 17  # Metal
            xemu_renderer = "VULKAN" if (allow_vulkan and tier == PerformanceTier.HIGH) else "OPENGL"

    elif info.os_type == OSType.WINDOWS:
        ra_audio = "wasapi"
        ra_input = "dinput"
        ra_joypad = "sdl2"
        if use_gl_fallback:
            ra_video = "gl"
            dolphin_backend = "OGL"
            pcsx2_renderer = 12  # OpenGL
            xemu_renderer = "OPENGL"
        elif tier == PerformanceTier.LOW:
            # Direct3D 11 is dramatically faster than OpenGL in fullscreen on Windows Intel/AMD iGPUs
            ra_video = "d3d11"
            dolphin_backend = "D3D"
            pcsx2_renderer = 12  # OpenGL (safe even on older DX11-only Windows GPUs)
            xemu_renderer = "OPENGL"
        elif allow_vulkan:
            ra_video = "vulkan"
            dolphin_backend = "Vulkan"
            pcsx2_renderer = 14  # Vulkan
            # xemu's Vulkan backend causes white-line artifacts/freezes on hybrid Optimus & entry GPUs (e.g. MX110)
            xemu_renderer = "VULKAN" if tier == PerformanceTier.HIGH else "OPENGL"
        else:
            ra_video = "d3d11"
            dolphin_backend = "D3D"
            pcsx2_renderer = 13  # Direct3D 12
            xemu_renderer = "OPENGL"

    else:  # OSType.LINUX
        ra_audio = "pulse"
        ra_input = "udev"
        ra_joypad = "sdl2"
        if tier == PerformanceTier.LOW or use_gl_fallback or not allow_vulkan:
            ra_video = "gl" if use_gl_fallback else "glcore"
            dolphin_backend = "OGL"
            pcsx2_renderer = 12  # OpenGL Hardware (NEVER Vulkan on HD 4400)
            xemu_renderer = "OPENGL"
        else:
            ra_video = "vulkan"
            dolphin_backend = "Vulkan"
            pcsx2_renderer = 14  # Vulkan
            xemu_renderer = "VULKAN" if tier == PerformanceTier.HIGH else "OPENGL"

    tier_name = {
        PerformanceTier.LOW: "Bajo (Seguro)",
        PerformanceTier.MEDIUM: "Medio (HD)",
        PerformanceTier.HIGH: "Alto (Ultra)",
    }[tier]
    api_label = ra_video.upper() if ra_video != "glcore" else "OpenGL"
    label = f"{tier_name} · {api_label} {scale}x"

    return GraphicsProfile(
        tier=tier,
        mode_requested=normalized_mode,
        label=label,
        allow_vulkan=allow_vulkan,
        internal_scale=scale,
        anisotropy=aniso,
        retroarch_video_driver=ra_video,
        retroarch_audio_driver=ra_audio,
        retroarch_input_driver=ra_input,
        retroarch_joypad_driver=ra_joypad,
        dolphin_gfx_backend=dolphin_backend,
        pcsx2_renderer=pcsx2_renderer,
        xemu_renderer=xemu_renderer,
    )


_CACHED_HARDWARE: HardwareInfo | None = None


def detect_hardware(refresh: bool = False) -> HardwareInfo:
    """Detect and cache current machine OS, architecture, CPU, RAM, and GPU."""
    global _CACHED_HARDWARE
    if _CACHED_HARDWARE is not None and not refresh:
        return _CACHED_HARDWARE

    os_type = detect_os()
    arch = detect_arch()
    cpu_threads = os.cpu_count() or 2
    cpu_name = _detect_cpu_name(os_type)
    ram_gb = _detect_ram_gb(os_type)
    gpu_name, has_vulkan = _detect_gpu_and_vulkan(os_type)
    is_apple_silicon = os_type == OSType.MACOS and (
        arch == "arm64" or "apple m" in gpu_name.lower() or "apple m" in cpu_name.lower()
    )

    _CACHED_HARDWARE = HardwareInfo(
        os_type=os_type,
        arch=arch,
        cpu_name=cpu_name,
        cpu_threads=cpu_threads,
        ram_gb=ram_gb,
        gpu_name=gpu_name,
        has_vulkan=has_vulkan,
        is_apple_silicon=is_apple_silicon,
    )
    logger.info("Hardware detectado: %s", _CACHED_HARDWARE.short_summary)
    return _CACHED_HARDWARE


if __name__ == "__main__":
    hw = detect_hardware(refresh=True)
    prof = build_graphics_profile(hw)
    print(f"  Hardware: {hw.short_summary}")
    print(f"  Perfil:   {prof.label}")
