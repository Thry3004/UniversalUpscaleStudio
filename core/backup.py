"""Transactional SHA-256 backup and one-click restore for game files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any

# Launchers such as CurseForge and Prism disable a mod by renaming it to `<name>.disabled`
DISABLED_SUFFIX = ".disabled"


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _local_path(root: Path, relative: str) -> Path:
    rel = Path(relative)
    if rel.anchor or ".." in rel.parts or not rel.parts:
        raise ValueError(f"Caminho relativo inválido: {relative}")
    if os.name == "nt" and any(":" in part for part in rel.parts):
        raise ValueError(f"Caminho relativo inválido: {relative}")
    target = root / rel
    if target.is_symlink() or target.resolve() != root.resolve() / rel:
        raise ValueError(f"O caminho usa um redirecionamento: {target}")
    return target


def local_file(root: Path, relative: str) -> Path:
    """Return a local file path and reject redirects or non-file destinations."""
    target = _local_path(root, relative)
    if target.exists() and not target.is_file():
        raise ValueError(f"O destino não é um arquivo: {target}")
    return target


def make_writable(path: Path) -> None:
    """Clear the Windows read-only attribute, which blocks replace and delete."""
    if os.name != "nt":
        return
    try:
        mode = path.stat().st_mode
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode | stat.S_IWRITE)
    except OSError:
        pass


def _fsync(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDWR if os.name == "nt" else os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write(target: Path, write: Callable[[Path], object]) -> None:
    """Prepare new content beside its destination, flush it, then replace the destination."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        write(temporary)
        make_writable(temporary)
        _fsync(temporary)
        if target.exists():
            make_writable(target)
        os.replace(temporary, target)
    finally:
        try:
            make_writable(temporary)
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def remove_file(path: Path) -> None:
    make_writable(path)
    path.unlink()


@dataclass(frozen=True, slots=True)
class BackupFileEntry:
    """Metadata for a single backed-up original file."""

    relative_path: str
    backup_relative_path: str
    sha256: str
    size_bytes: int


@dataclass(slots=True)
class BackupManifest:
    """Transactional manifest stored in `backups/<game_id>/manifest.json`."""

    game_id: str
    game_name: str
    game_dir: str
    created_at: str
    files: list[BackupFileEntry] = field(default_factory=list)
    added_files: list[str] = field(default_factory=list)
    extra_metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "game_id": self.game_id,
            "game_name": self.game_name,
            "game_dir": self.game_dir,
            "created_at": self.created_at,
            "files": [asdict(f) for f in self.files],
            "added_files": list(self.added_files),
            "extra_metadata": dict(self.extra_metadata),
        }

    @classmethod
    def from_dict(cls, data: Any) -> BackupManifest:
        if not isinstance(data, dict):
            raise ValueError("O manifesto de backup não é um objeto JSON.")
        files = data.get("files", [])
        added = data.get("added_files", [])
        extra = data.get("extra_metadata", {})
        if not isinstance(files, list) or not isinstance(added, list) or not isinstance(extra, dict):
            raise ValueError("O manifesto de backup tem campos com tipos inesperados.")
        entries = [BackupFileEntry(**item) for item in files if isinstance(item, dict)]
        if len(entries) != len(files):
            raise ValueError("O manifesto de backup tem entradas inválidas.")
        return cls(
            game_id=str(data["game_id"]),
            game_name=str(data["game_name"]),
            game_dir=str(data["game_dir"]),
            created_at=str(data["created_at"]),
            files=entries,
            added_files=[str(p) for p in added],
            extra_metadata=dict(extra),
        )


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """Outcome of a restore operation."""

    success: bool
    restored_files: list[str]
    removed_files: list[str]
    message: str
    warnings: list[str] = field(default_factory=list)


class BackupManager:
    """Manages SHA-256 verified snapshots and 1-click restores per game."""

    def __init__(self, backups_dir: Path) -> None:
        self.backups_dir = backups_dir

    def game_backup_dir(self, game_id: str) -> Path:
        path = Path(game_id)
        target = self.backups_dir / path
        if (
            path.anchor or len(path.parts) != 1 or path.name == ".."
            or target.is_symlink() or target.resolve() != self.backups_dir.resolve() / path
        ):
            raise ValueError("Identificador de backup inválido.")
        return target

    def manifest_path(self, game_id: str) -> Path:
        return self.game_backup_dir(game_id) / "manifest.json"

    def has_backup(self, game_id: str) -> bool:
        return self.manifest_path(game_id).exists()

    def get_manifest(self, game_id: str) -> BackupManifest | None:
        mpath = self.manifest_path(game_id)
        if not mpath.exists():
            return None
        try:
            data = json.loads(mpath.read_text(encoding="utf-8"))
            return BackupManifest.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def _unreadable_message(self, game_id: str) -> str:
        return (
            f"O manifesto de backup em {self.manifest_path(game_id)} está ilegível. Confira os "
            "arquivos do jogo e apague a pasta desse backup para liberar novas aplicações."
        )

    def create_snapshot(
        self,
        game_id: str,
        game_name: str,
        game_dir: Path,
        target_rel_paths: list[str],
        added_rel_paths: list[str],
        extra_metadata: dict[str, Any] | None = None,
        launcher: tuple[Path, bytes] | None = None,
    ) -> BackupManifest:
        """Create or update a transactional snapshot before modifying game files.

        If a baseline backup already exists, original file snapshots are preserved
        and only newly introduced `added_rel_paths` are appended.
        """
        bdir = self.game_backup_dir(game_id)
        files_root = _local_path(bdir, "files")
        files_root.mkdir(parents=True, exist_ok=True)

        existing = self.get_manifest(game_id)
        if existing is None and self.has_backup(game_id):
            raise ValueError(self._unreadable_message(game_id))
        if existing is not None and Path(existing.game_dir).resolve() != game_dir.resolve():
            raise ValueError("O manifesto pertence a outro diretório de instalação.")
        metadata = dict(extra_metadata or {})
        absent_dirs = set()
        for relative in [*target_rel_paths, *added_rel_paths]:
            target = local_file(game_dir, relative)
            for parent in target.relative_to(game_dir).parents:
                if parent != Path(".") and not (game_dir / parent).exists():
                    absent_dirs.add(parent.as_posix())
        if absent_dirs:
            previous_dirs = existing.extra_metadata.get("created_dirs", []) if existing else []
            metadata["created_dirs"] = sorted(absent_dirs.union(previous_dirs))
        if launcher is not None:
            if existing and existing.extra_metadata.get("launcher"):
                raise ValueError("Restaure o snapshot anterior antes de alterar o backup do launcher.")
            launcher_path, launcher_contents = launcher
            launcher_backup = local_file(bdir, "launcher.original")
            atomic_write(launcher_backup, lambda tmp: shutil.copyfile(launcher_path, tmp))
            metadata["launcher"] = {
                "path": str(launcher_path),
                "original_hash": compute_sha256(launcher_backup),
                "applied_hash": hashlib.sha256(launcher_contents).hexdigest(),
            }
        manifest = existing or BackupManifest(
            game_id=game_id,
            game_name=game_name,
            game_dir=str(game_dir.resolve()),
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        known = {entry.relative_path for entry in manifest.files} | set(manifest.added_files)
        for relative in [*target_rel_paths, *added_rel_paths]:
            normalized = Path(relative).as_posix()
            if normalized in known:
                continue
            source = local_file(game_dir, normalized)
            if source.is_file():
                manifest.files.append(self._copy_and_hash(source, normalized, files_root))
            else:
                manifest.added_files.append(normalized)
            known.add(normalized)
        manifest.extra_metadata.update(metadata)
        self.write_manifest(game_id, manifest)
        return manifest

    def record_deployed(self, game_id: str, game_dir: Path, relative_paths: Iterable[str]) -> None:
        """Store the SHA-256 of files just written, so restore can tell later edits apart."""
        manifest = self.get_manifest(game_id)
        if manifest is None:
            return
        deployed = dict(manifest.extra_metadata.get("deployed", {}))
        for relative in relative_paths:
            path = local_file(game_dir, relative)
            if path.is_file():
                deployed[Path(relative).as_posix()] = compute_sha256(path)
        manifest.extra_metadata["deployed"] = deployed
        self.write_manifest(game_id, manifest)

    def restore_original(
        self,
        game_id: str,
        dry_run: bool = False,
        *,
        expected_game_dir: Path | None = None,
        launcher_path: Path | None = None,
        discard: bool = True,
        rewritten_by_mod: frozenset[str] = frozenset(),
    ) -> RestoreResult:
        """Verify SHA-256 hashes, restore original files, and remove injected files.

        `rewritten_by_mod` lists file names (case-insensitive) the deployed mod itself rewrites
        while the game runs (OptiScaler saves its INI): they are restored/removed even if changed.
        Other files changed after the app wrote them (a game update, a user edit) are kept and
        reported as warnings instead of being overwritten or deleted.
        """
        manifest = self.get_manifest(game_id)
        if manifest is None or manifest.game_id != game_id:
            if self.has_backup(game_id):
                return RestoreResult(False, [], [], self._unreadable_message(game_id))
            return RestoreResult(
                success=False,
                restored_files=[],
                removed_files=[],
                message=f"Nenhum backup encontrado para '{game_id}'.",
            )

        bdir = self.game_backup_dir(game_id)
        game_dir = Path(manifest.game_dir)
        if expected_game_dir is not None and game_dir.resolve() != expected_game_dir.resolve():
            return RestoreResult(False, [], [], "O manifesto pertence a outro jogo.")

        originals = []
        warnings: list[str] = []
        restored: list[str] = []
        launcher = manifest.extra_metadata.get("launcher")
        deployed = manifest.extra_metadata.get("deployed", {})
        deployed = deployed if isinstance(deployed, dict) else {}

        rewritable = {name.casefold() for name in rewritten_by_mod}

        def changed_since_apply(relative: str, path: Path) -> bool:
            if Path(relative).name.casefold() in rewritable:
                return False
            expected = deployed.get(relative)
            if expected and path.is_file() and compute_sha256(path) != expected:
                warnings.append(
                    f"{relative} mudou depois da aplicação (atualização do jogo ou edição) e foi mantido."
                )
                return True
            return False

        try:
            files_root = _local_path(bdir, "files")
            if not game_dir.is_dir():
                raise ValueError("O diretório original do jogo está indisponível.")
            for entry in manifest.files:
                dest = local_file(game_dir, entry.relative_path)
                backup_file = local_file(files_root, entry.backup_relative_path)
                if not backup_file.is_file() or compute_sha256(backup_file) != entry.sha256:
                    raise ValueError(f"Falha de integridade SHA-256 em {entry.relative_path}")
                if changed_since_apply(entry.relative_path, dest):
                    continue
                originals.append((dest, backup_file))
                restored.append(entry.relative_path)

            added = []
            for rel in manifest.added_files:
                path = local_file(game_dir, rel)
                if not path.is_file():
                    disabled = local_file(game_dir, rel + DISABLED_SUFFIX)
                    path = disabled if disabled.is_file() else path
                if path.is_file() and not changed_since_apply(rel, path):
                    added.append(path)
            created_dirs = [
                _local_path(game_dir, rel) for rel in manifest.extra_metadata.get("created_dirs", [])
            ]
            if launcher:
                if launcher_path is None or launcher_path != Path(launcher["path"]):
                    raise ValueError("O arquivo de configuração original do launcher não está disponível.")
                backup_file = local_file(bdir, "launcher.original")
                if compute_sha256(backup_file) != launcher["original_hash"]:
                    raise ValueError("Falha de integridade SHA-256 no backup do launcher.")
                current_hash = compute_sha256(launcher_path) if launcher_path.exists() else None
                if current_hash not in (None, launcher["original_hash"], launcher["applied_hash"]):
                    warnings.append(
                        "A configuração do launcher mudou desde a aplicação e foi mantida. Remova as "
                        f"variáveis do aplicativo à mão ou compare com o original em {backup_file}."
                    )
                else:
                    originals.append((launcher_path, backup_file))
                    restored.append(str(launcher_path))

            if not dry_run:
                self._restore_files(bdir, originals, added)
                for directory in sorted(created_dirs, key=lambda path: len(path.parts), reverse=True):
                    if directory.is_dir() and not any(directory.iterdir()):
                        directory.rmdir()
                if discard:
                    self.discard(game_id)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return RestoreResult(False, [], [], str(exc))

        removed = [path.relative_to(game_dir).as_posix() for path in added]
        prefix = "[DRY-RUN] " if dry_run else ""
        return RestoreResult(
            success=True,
            restored_files=restored,
            removed_files=removed,
            message=(
                f"{prefix}Restauração concluída: {len(restored)} arquivo(s) restaurado(s), "
                f"{len(removed)} arquivo(s) injetado(s) removido(s)."
            ),
            warnings=warnings,
        )

    @staticmethod
    def _restore_files(
        backup_dir: Path, originals: list[tuple[Path, Path]], added: list[Path]
    ) -> None:
        with TemporaryDirectory(dir=backup_dir) as staging:
            staged = {}
            for index, path in enumerate([*(dest for dest, _ in originals), *added]):
                before = Path(staging) / str(index) if path.is_file() else None
                if before is not None:
                    shutil.copyfile(path, before)
                staged[path] = before

            written = []
            try:
                for dest, backup_file in originals:
                    atomic_write(dest, lambda tmp, source=backup_file: shutil.copyfile(source, tmp))
                    written.append(dest)
                for target in added:
                    remove_file(target)
                    written.append(target)
            except OSError as exc:
                remaining_errors = []
                for path in reversed(written):
                    try:
                        before = staged[path]
                        if before is None:
                            path.unlink(missing_ok=True)
                        else:
                            atomic_write(path, lambda tmp, source=before: shutil.copyfile(source, tmp))
                    except OSError as undo_error:
                        remaining_errors.append(str(undo_error))
                if remaining_errors:
                    raise OSError(f"{exc}. A restauração pode ser retomada: {' | '.join(remaining_errors)}") from exc
                raise

    @staticmethod
    def _copy_and_hash(src: Path, norm_rel: str, files_root: Path) -> BackupFileEntry:
        dest = local_file(files_root, norm_rel)
        atomic_write(dest, lambda tmp: shutil.copyfile(src, tmp))
        return BackupFileEntry(
            relative_path=norm_rel,
            backup_relative_path=norm_rel,
            sha256=compute_sha256(dest),
            size_bytes=dest.stat().st_size,
        )

    def discard(self, game_id: str) -> None:
        directory = self.game_backup_dir(game_id)
        manifest = self.manifest_path(game_id)
        make_writable(manifest)
        manifest.unlink()
        for path in directory.rglob("*"):
            make_writable(path)
        shutil.rmtree(directory, ignore_errors=True)

    def write_manifest(self, game_id: str, manifest: BackupManifest) -> None:
        payload = json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False)
        atomic_write(self.manifest_path(game_id), lambda tmp: tmp.write_text(payload, encoding="utf-8"))
