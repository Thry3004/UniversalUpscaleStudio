"""Tests for Minecraft instance scanning, catalog profiles and the install/restore engine."""

from __future__ import annotations

import hashlib
import json
import zipfile
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

import core.minecraft_engine as minecraft_engine
from core.backup import BackupManager
from core.gpu_detector import build_gpu_info, is_integrated_gpu, nvidia_architecture
from core.minecraft_catalog import (
    SUNDIAL_LITE_130,
    SUPER_RESOLUTION_FORGE_1201,
    TESTED_COMBOS,
    select_profile,
)
from core.minecraft_engine import (
    STATE_AVAILABLE,
    STATE_INSTALLED,
    STATE_INSTALLED_MODIFIED,
    STATE_MISSING,
    MinecraftEngine,
    _mentions_path,
)
from core.minecraft_scanner import (
    LAUNCHER_CURSEFORGE,
    LAUNCHER_PRISM,
    read_mod_info,
    scan_instances,
)
from core.paths import ensure_directories, get_app_paths
from core.scanner import UserConfigManager

RTX_3060 = build_gpu_info("NVIDIA GeForce RTX 3060", "NVIDIA", 12288, "621.47", "test")


def _jar(path: Path, mod_id: str, version: str, extra: dict[str, bytes] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "META-INF/mods.toml",
            f'modLoader="javafml"\n[[mods]] # main\nmodId="{mod_id}"\nversion="{version}"\n'
            f'displayName="{mod_id.title()}"\n[[dependencies.{mod_id}]]\nmodId="minecraft"\n',
        )
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return path


def _shaderpack(path: Path, adapted: bool) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("shaders/shaders.properties", "")
        if adapted:
            archive.writestr("shaders/superresolution.json", "{}")
    return path


def _curseforge_instance(root: Path, name: str, mc: str = "1.20.1", forge: str = "47.4.0") -> Path:
    inst = root / name
    inst.mkdir(parents=True)
    (inst / "minecraftinstance.json").write_text(
        json.dumps({
            "name": name,
            "gameVersion": mc,
            "baseModLoader": {"name": f"forge-{forge}", "forgeVersion": forge, "type": 1},
            "javaArgsOverride": "-agentpath:C:\\fg\\fgunlock.dll",
        }),
        encoding="utf-8",
    )
    _jar(inst / "mods" / "oculus-mc1.20.1-1.8.0.jar", "oculus", "1.8.0")
    return inst


def _fake_catalog_file(base, tmp_path: Path, content: bytes):
    """A catalog entry pointing at small test content instead of the real 33 MB jar."""
    return replace(base, sha256=hashlib.sha256(content).hexdigest(), size=len(content))


@pytest.fixture
def small_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Replace the catalog files with small synthetic ones that keep the real metadata."""
    sr_bytes = _jar(tmp_path / "build" / SUPER_RESOLUTION_FORGE_1201.file_name,
                    "super_resolution", SUPER_RESOLUTION_FORGE_1201.version).read_bytes()
    shader_bytes = _shaderpack(tmp_path / "build" / SUNDIAL_LITE_130.file_name, adapted=True).read_bytes()
    sr = _fake_catalog_file(SUPER_RESOLUTION_FORGE_1201, tmp_path, sr_bytes)
    shader = _fake_catalog_file(SUNDIAL_LITE_130, tmp_path, shader_bytes)
    combo = replace(TESTED_COMBOS[0], super_resolution=sr, shaders={"sundial_lite": shader})
    monkeypatch.setattr("core.minecraft_catalog.TESTED_COMBOS", (combo,))
    return {"sr": (sr, sr_bytes), "shader": (shader, shader_bytes)}


def _engine(tmp_path: Path, platform: str = "win32", gpu=RTX_3060, running: bool = False, glibc=(2, 39)):
    env = {"LOCALAPPDATA": str(tmp_path / "local"), "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
           "XDG_DATA_HOME": str(tmp_path / "data")}
    paths = ensure_directories(get_app_paths(platform_override=platform, env_override=env))
    lines = [f'javaw.exe -Xmx8G --gameDir "{tmp_path / "Instances" / "Pack"}"'] if running else []
    engine = MinecraftEngine(
        paths, BackupManager(paths.backups_dir), UserConfigManager(paths.config_file), gpu,
        platform_override=platform, process_lister=lambda: lines,
        glibc_getter=lambda: glibc, in_use_checker=lambda _paths: False,
    )
    return engine, paths


def _put_in_repo(engine: MinecraftEngine, small_catalog: dict) -> None:
    engine.repo_dir.mkdir(parents=True, exist_ok=True)
    for item, data in small_catalog.values():
        (engine.repo_dir / item.file_name).write_bytes(data)


def test_gpu_architecture_and_integrated_detection() -> None:
    assert nvidia_architecture("NVIDIA GeForce RTX 2060 SUPER") == "turing"
    assert nvidia_architecture("NVIDIA GeForce RTX 3060") == "ampere"
    assert nvidia_architecture("NVIDIA RTX A4000") == "ampere"
    assert nvidia_architecture("Quadro RTX 4000") == "turing"
    assert nvidia_architecture("NVIDIA GeForce RTX 4070") == "ada"
    assert nvidia_architecture("NVIDIA GeForce RTX 5080") == "blackwell"
    assert nvidia_architecture("AMD Radeon RX 7800 XT") is None

    def gpu(model: str, vendor: str, vram: int = 8192):
        return build_gpu_info(model, vendor, vram, "x", "test")

    assert is_integrated_gpu(gpu("AMD Radeon(TM) Vega 8 Graphics", "Advanced Micro Devices, Inc.", 2048))
    assert is_integrated_gpu(gpu("AMD Radeon(TM) Graphics", "Advanced Micro Devices, Inc.", 512))
    assert is_integrated_gpu(gpu(
        "Advanced Micro Devices, Inc. [AMD/ATI] Cezanne [Radeon Vega Series / Radeon Vega Mobile Series] (rev c5)",
        "AMD", 0,
    ))
    assert is_integrated_gpu(gpu("Intel(R) UHD Graphics 630", "Intel Corporation", 1024))
    assert is_integrated_gpu(gpu("Intel(R) Arc(TM) Graphics", "Intel Corporation", 128))
    assert not is_integrated_gpu(gpu("Intel(R) Arc(TM) B580 Graphics", "Intel Corporation", 12288))
    assert not is_integrated_gpu(gpu("AMD Radeon RX Vega 56", "Advanced Micro Devices, Inc.", 8192))
    assert not is_integrated_gpu(gpu("AMD Radeon RX 6800M", "Advanced Micro Devices, Inc.", 12288))
    assert not is_integrated_gpu(RTX_3060)


def test_profiles_per_gpu() -> None:
    assert select_profile(RTX_3060, "win32").id == "nvidia_dlss"
    assert any("RTX 30" in note for note in select_profile(RTX_3060, "win32").notes)
    apu = build_gpu_info("AMD Radeon(TM) Vega 8 Graphics", "AMD", 2048, "x", "test")
    assert select_profile(apu, "linux").id == "integrated_fsr"
    radeon = build_gpu_info("AMD Radeon RX 7800 XT", "AMD", 16384, "x", "test")
    profile = select_profile(radeon, "linux")
    assert profile.id == "amd_intel_fsr"
    assert any('upscale_algo = "fsr"' == s.config_key for s in profile.settings)


def test_read_mod_info_forge_fabric_and_optifine(tmp_path: Path) -> None:
    forge = _jar(tmp_path / "a.jar", "embeddium", "0.3.31")
    with zipfile.ZipFile(forge, "a") as archive:
        archive.writestr("META-INF/MANIFEST.MF", "Implementation-Version: 9.9\n")
    info = read_mod_info(forge)
    assert info is not None and info.mod_id == "embeddium" and info.version == "0.3.31"

    templated = tmp_path / "t.jar"
    with zipfile.ZipFile(templated, "w") as archive:
        archive.writestr("META-INF/mods.toml", '[[mods]]\nmodId="x"\nversion="${file.jarVersion}"\n')
        archive.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nImplementation-Version: 2.1.0\n")
    assert read_mod_info(templated).version == "2.1.0"

    fabric = tmp_path / "f.jar"
    with zipfile.ZipFile(fabric, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"id": "resolutioncontrol", "version": "3.0", "name": "RC"}))
    assert read_mod_info(fabric).mod_id == "resolutioncontrol"

    optifine = tmp_path / "OptiFine_1.20.1_HD_U_I6.jar"
    with zipfile.ZipFile(optifine, "w") as archive:
        archive.writestr("optifine/Installer.class", b"")
    assert read_mod_info(optifine).mod_id == "optifine"


def test_scan_curseforge_and_prism_instances(tmp_path: Path) -> None:
    cf_root = tmp_path / "curseforge" / "Instances"
    inst = _curseforge_instance(cf_root, "ATM9")
    _shaderpack(inst / "shaderpacks" / "Sundial Lite v1.3.0.zip", adapted=True)
    _shaderpack(inst / "shaderpacks" / "Complementary.zip", adapted=False)
    (inst / "mods" / "disabled.jar.disabled").write_bytes(b"x")
    (inst / "config").mkdir()
    (inst / "config" / "oculus.properties").write_text(
        "#Oculus\nenableShaders=true\nshaderPack=Sundial Lite v1.3.0.zip\n", encoding="utf-8"
    )
    (cf_root / "not-an-instance").mkdir()

    prism_root = tmp_path / "prism" / "instances"
    prism = prism_root / "Fabric Pack"
    (prism / "minecraft" / "mods").mkdir(parents=True)
    (prism / "instance.cfg").write_text("[General]\nname=Meu Fabric\nJvmArgs=-Xmx4G\n", encoding="utf-8")
    (prism / "mmc-pack.json").write_text(json.dumps({"components": [
        {"uid": "net.minecraft", "version": "1.21.1"},
        {"uid": "net.fabricmc.fabric-loader", "version": "0.16.9"},
    ]}), encoding="utf-8")

    found = scan_instances([(LAUNCHER_CURSEFORGE, cf_root), (LAUNCHER_PRISM, prism_root)])
    by_name = {i.name: i for i in found}
    atm9, fabric = by_name["ATM9"], by_name["Meu Fabric"]
    assert (atm9.minecraft_version, atm9.loader, atm9.loader_version) == ("1.20.1", "forge", "47.4.0")
    assert [m.mod_id for m in atm9.mods] == ["oculus"]
    assert {p.name: p.sr_adapted for p in atm9.shaderpacks} == {"Complementary.zip": False, "Sundial Lite v1.3.0.zip": True}
    assert atm9.active_shader == "Sundial Lite v1.3.0.zip" and atm9.shaders_enabled is True
    assert atm9.has_fg_unlock_agent
    assert (fabric.launcher, fabric.loader, fabric.loader_version) == (LAUNCHER_PRISM, "fabric", "0.16.9")
    assert fabric.game_dir == (prism / "minecraft").resolve()
    assert fabric.instance_id != atm9.instance_id


def test_check_blocks_untested_and_incompatible(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    root = tmp_path / "Instances"
    _curseforge_instance(root, "Newer Forge", forge="47.4.4")
    _curseforge_instance(root, "Other MC", mc="1.21.1")
    optifine = _curseforge_instance(root, "With OptiFine")
    _jar(optifine / "mods" / "renderscale.jar", "renderscale", "1.0")
    no_oculus = _curseforge_instance(root, "No Oculus")
    (no_oculus / "mods" / "oculus-mc1.20.1-1.8.0.jar").unlink()
    old_sr = _curseforge_instance(root, "Old SR")
    _jar(old_sr / "mods" / "sr-old.jar", "super_resolution", "0.9.2-alpha.2")

    found = {i.name: engine.check(i) for i in scan_instances([(LAUNCHER_CURSEFORGE, root)])}
    assert "Forge 47.4.4 não foi testado" in found["Newer Forge"].blockers[0]
    assert found["Other MC"].combo is None and found["Other MC"].summary == "Versão não testada"
    assert any("RenderScale" in b for b in found["With OptiFine"].blockers)
    assert any("Oculus" in b for b in found["No Oculus"].blockers)
    assert any("0.9.2-alpha.2" in b for b in found["Old SR"].blockers)


def test_linux_glibc_requirement(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path, platform="linux", glibc=(2, 36))
    _put_in_repo(engine, small_catalog)
    _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    assert any("glibc 2.36" in b for b in engine.check(instance).blockers)


def test_missing_and_tampered_downloads(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    report = engine.check(instance)
    assert {f.state for f in report.files} == {STATE_MISSING}
    assert any("modrinth.com" in b for b in report.blockers)

    _put_in_repo(engine, small_catalog)
    sr, _ = small_catalog["sr"]
    (engine.repo_dir / sr.file_name).write_bytes(b"tampered")
    report = engine.check(instance)
    assert any("não confere com o SHA-256" in b for b in report.blockers)

    # A correct copy under another name is still found by its hash
    (engine.repo_dir / "renamed.jar").write_bytes(small_catalog["sr"][1])
    report = engine.check(instance)
    assert report.files[0].state == STATE_AVAILABLE
    assert report.files[0].source.name == "renamed.jar"


def test_apply_dry_run_install_and_restore(tmp_path: Path, small_catalog) -> None:
    engine, paths = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst_dir = _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]

    dry = engine.apply(instance, dry_run=True)
    assert dry.success and dry.dry_run
    assert all(a.startswith("[DRY-RUN]") for a in dry.actions)
    assert not (inst_dir / "shaderpacks").exists()
    assert not engine.backup.has_backup(instance.instance_id)

    res = engine.apply(instance)
    assert res.success, res.error
    sr, sr_bytes = small_catalog["sr"]
    assert (inst_dir / "mods" / sr.file_name).read_bytes() == sr_bytes
    assert (inst_dir / "shaderpacks" / SUNDIAL_LITE_130.file_name).is_file()
    assert UserConfigManager(paths.config_file).get_applied_profile(instance.instance_id) == {"minecraft": "nvidia_dlss"}

    rescanned = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    report = engine.check(rescanned)
    assert report.installed and {f.state for f in report.files} == {STATE_INSTALLED}
    again = engine.apply(rescanned)
    assert again.success and "já está instalado" in again.actions[0]

    restored = engine.restore(rescanned)
    assert restored.success, restored.error
    assert not (inst_dir / "mods" / sr.file_name).exists()
    assert not (inst_dir / "shaderpacks").exists()
    assert (inst_dir / "mods" / "oculus-mc1.20.1-1.8.0.jar").is_file()
    assert UserConfigManager(paths.config_file).get_applied_profile(instance.instance_id) is None


def test_existing_modified_sr_is_kept_and_only_shader_installed(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst_dir = _curseforge_instance(tmp_path / "Instances", "Pack")
    patched = _jar(inst_dir / "mods" / "sr-patched.jar", "super_resolution",
                   SUPER_RESOLUTION_FORGE_1201.version, {"forge/FrameGenerationToggleKey.class": b"x"})
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    report = engine.check(instance)
    assert report.files[0].state == STATE_INSTALLED_MODIFIED
    assert report.warnings and not report.blockers

    res = engine.apply(instance)
    assert res.success, res.error
    assert len(res.actions) == 2 and "Sundial" in res.actions[0]
    engine.restore(instance)
    assert patched.is_file()


def test_refuses_while_game_is_running(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path, running=True)
    _put_in_repo(engine, small_catalog)
    _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    res = engine.apply(instance)
    assert not res.success and "Feche o Minecraft" in res.error


def test_restore_keeps_files_changed_after_install(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst_dir = _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    assert engine.apply(instance).success
    sr, _ = small_catalog["sr"]
    (inst_dir / "mods" / sr.file_name).write_bytes(b"user patched it")
    res = engine.restore(instance)
    assert res.success, res.error
    assert any(sr.file_name in w for w in res.warnings)
    assert (inst_dir / "mods" / sr.file_name).read_bytes() == b"user patched it"
    assert not (inst_dir / "shaderpacks" / SUNDIAL_LITE_130.file_name).exists()


def test_failed_copy_rolls_back(tmp_path: Path, small_catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst_dir = _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    real_hash = minecraft_engine.compute_sha256
    calls = {"n": 0}

    def flaky_hash(path: Path) -> str:
        if path.name.startswith("tmp"):
            calls["n"] += 1
            if calls["n"] == 2:
                return "0" * 64  # second copy comes out corrupted
        return real_hash(path)

    monkeypatch.setattr(minecraft_engine, "compute_sha256", flaky_hash)
    res = engine.apply(instance)
    assert not res.success and "voltou ao estado anterior" in res.error
    assert not (inst_dir / "mods" / SUPER_RESOLUTION_FORGE_1201.file_name).exists()
    assert not (inst_dir / "shaderpacks").exists()
    assert not engine.backup.has_backup(instance.instance_id)


def test_mentions_path_boundaries() -> None:
    inst = Path(r"C:\Users\u\curseforge\minecraft\Instances\ATM9")
    assert _mentions_path(r'javaw.exe --gameDir "C:\Users\u\curseforge\minecraft\Instances\ATM9" --x', inst, True)
    assert _mentions_path(r"javaw.exe --gameDir C:\users\U\curseforge\minecraft\Instances\ATM9 --width 1", inst, True)
    assert _mentions_path(r"-Djava.library.path=C:\Users\u\curseforge\minecraft\Instances\ATM9\natives", inst, True)
    assert not _mentions_path(
        r'javaw.exe --gameDir "C:\Users\u\curseforge\minecraft\Instances\ATM9 - DLSS Teste"', inst, True
    )
    linux = PurePosixPath("/home/u/.local/share/PrismLauncher/instances/Pack")
    assert _mentions_path("java\0-cp\0x\0cwd=/home/u/.local/share/PrismLauncher/instances/Pack/minecraft/", linux, False)
    assert not _mentions_path("java\0cwd=/home/u/.local/share/PrismLauncher/instances/Pack2/minecraft/", linux, False)


def test_failed_reinstall_keeps_files_from_earlier_installs(tmp_path: Path, small_catalog, monkeypatch) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst_dir = _curseforge_instance(tmp_path / "Instances", "Pack")
    root = tmp_path / "Instances"
    assert engine.apply(scan_instances([(LAUNCHER_CURSEFORGE, root)])[0]).success
    sr, _ = small_catalog["sr"]
    patched = inst_dir / "mods" / sr.file_name
    with zipfile.ZipFile(patched, "a") as archive:  # the user patches the jar (same version)
        archive.writestr("patch.class", b"x")
    (inst_dir / "shaderpacks" / SUNDIAL_LITE_130.file_name).unlink()
    patched_bytes = patched.read_bytes()

    def disk_full(*_args):
        raise OSError("disco cheio")

    monkeypatch.setattr(minecraft_engine, "atomic_write", disk_full)
    instance = scan_instances([(LAUNCHER_CURSEFORGE, root)])[0]
    res = engine.apply(instance)
    assert not res.success and "estado anterior" in res.error
    assert patched.read_bytes() == patched_bytes
    manifest = engine.backup.get_manifest(instance.instance_id)
    assert manifest is not None and f"mods/{sr.file_name}" in manifest.added_files


def test_corrupt_jar_does_not_stop_the_scan(tmp_path: Path) -> None:
    inst = _curseforge_instance(tmp_path / "Instances", "Pack")
    good = _jar(tmp_path / "tmp.jar", "embeddium", "0.3.31").read_bytes()
    (inst / "mods" / "broken.jar").write_bytes(good[:40] + b"\xff" * 30 + good[70:])
    found = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])
    assert len(found) == 1 and found[0].find_mod("oculus") is not None


def test_toml_inline_tables_and_multiline_strings(tmp_path: Path) -> None:
    jar = tmp_path / "x.jar"
    toml = (
        "\ufeffmodLoader='javafml'\n"
        "mods = [ { modId = 'renderscale', version = '2.0', description = '''line\n[Features]\n''' } ]\n"
    )
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("META-INF/mods.toml", toml)
    info = read_mod_info(jar)
    assert info is not None and (info.mod_id, info.version) == ("renderscale", "2.0")


def test_duplicate_and_disabled_super_resolution_are_conflicts(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    root = tmp_path / "Instances"
    version = SUPER_RESOLUTION_FORGE_1201.version
    dup = _curseforge_instance(root, "Dup")
    _jar(dup / "mods" / "sr-a.jar", "super_resolution", version)
    _jar(dup / "mods" / "sr-b.jar", "super_resolution", version)
    disabled = _curseforge_instance(root, "Disabled")
    _jar(disabled / "mods" / "sr.jar.disabled", "super_resolution", version)
    reports = {i.name: engine.check(i) for i in scan_instances([(LAUNCHER_CURSEFORGE, root)])}
    assert any("2 cópias" in b for b in reports["Dup"].blockers)
    assert any("desativado no launcher" in b for b in reports["Disabled"].blockers)


def test_installed_with_new_problem_is_flagged(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst = _curseforge_instance(tmp_path / "Instances", "Pack")
    assert engine.apply(scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]).success
    _jar(inst / "mods" / "renderscale.jar", "renderscale", "1.0")
    report = engine.check(scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0])
    assert report.summary == "Instalado, com problemas"


def test_flatpak_instance_glibc_is_a_warning(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path, platform="linux", glibc=(2, 35))
    _put_in_repo(engine, small_catalog)
    root = tmp_path / ".var" / "app" / "org.prismlauncher.PrismLauncher" / "data" / "Instances"
    _curseforge_instance(root, "Pack")
    report = engine.check(scan_instances([(LAUNCHER_CURSEFORGE, root)])[0])
    assert not any("glibc" in b for b in report.blockers)
    assert any("Flatpak" in w for w in report.warnings)


def test_restore_also_removes_a_jar_the_launcher_disabled(tmp_path: Path, small_catalog) -> None:
    engine, _ = _engine(tmp_path)
    _put_in_repo(engine, small_catalog)
    inst = _curseforge_instance(tmp_path / "Instances", "Pack")
    instance = scan_instances([(LAUNCHER_CURSEFORGE, tmp_path / "Instances")])[0]
    assert engine.apply(instance).success
    sr, _ = small_catalog["sr"]
    jar = inst / "mods" / sr.file_name
    jar.rename(jar.with_name(jar.name + ".disabled"))
    assert engine.restore(instance).success
    assert not list((inst / "mods").glob("super_resolution*"))
