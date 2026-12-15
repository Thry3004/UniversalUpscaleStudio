"""Tests for cross-platform path resolution."""

from pathlib import Path

from core.paths import APP_NAME, ensure_directories, get_app_paths


def test_windows_paths_use_localappdata(tmp_path: Path) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    paths = get_app_paths(platform_override="win32", env_override=env)
    expected_root = tmp_path / APP_NAME
    assert paths.data_dir == expected_root
    assert paths.config_dir == expected_root / "config"
    assert paths.backups_dir == expected_root / "backups"
    assert paths.mods_repo_dir == expected_root / "mods_repo"
    assert paths.config_file == expected_root / "config" / "config.json"


def test_linux_paths_respect_xdg_env(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    data = tmp_path / "data"
    env = {"XDG_CONFIG_HOME": str(cfg), "XDG_DATA_HOME": str(data)}
    paths = get_app_paths(platform_override="linux", env_override=env)
    assert paths.config_dir == cfg / APP_NAME
    assert paths.data_dir == data / APP_NAME
    assert paths.backups_dir == data / APP_NAME / "backups"
    assert paths.mods_repo_dir == data / APP_NAME / "mods_repo"
    assert paths.config_file == cfg / APP_NAME / "config.json"


def test_ensure_directories_creates_tree(tmp_path: Path) -> None:
    env = {"XDG_CONFIG_HOME": str(tmp_path / "c"), "XDG_DATA_HOME": str(tmp_path / "d")}
    paths = ensure_directories(get_app_paths(platform_override="linux", env_override=env))
    assert paths.config_dir.is_dir()
    assert paths.data_dir.is_dir()
    assert paths.backups_dir.is_dir()
    assert paths.mods_repo_dir.is_dir()
    assert paths.logs_dir.is_dir()
