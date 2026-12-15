"""Transactional SHA-256 backup and one-click restore for game files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import Any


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


def atomic_write(target: Path, write: Callable[[Path], object]) -> None:
    """Prepare new content beside its destination before replacing it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        write(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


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
    def from_dict(cls, data: dict[str, Any]) -> BackupManifest:
        entries = [BackupFileEntry(**item) for item in data.get("files", [])]
        return cls(
            game_id=str(data["game_id"]),
            game_name=str(data["game_name"]),
            game_dir=str(data["game_dir"]),
            created_at=str(data["created_at"]),
            files=entries,
            added_files=[str(p) for p in data.get("added_files", [])],
            extra_metadata=dict(data.get("extra_metadata", {})),
        )


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """Outcome of a restore operation."""

    success: bool
    restored_files: list[str]
    removed_files: list[str]
    message: str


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
        except (OSError, json.JSONDecodeError, KeyError, TypeError):
            return None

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
            raise ValueError("O manifesto de backup existente está ilegível.")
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
            atomic_write(launcher_backup, lambda tmp: shutil.copy2(launcher_path, tmp))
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
        self._write_manifest_atomic(self.manifest_path(game_id), manifest)
        return manifest

    def restore_original(
        self,
        game_id: str,
        dry_run: bool = False,
        *,
        expected_game_dir: Path | None = None,
        launcher_path: Path | None = None,
        discard: bool = True,
    ) -> RestoreResult:
        """Verify SHA-256 hashes, restore original files, and remove injected files."""
        manifest = self.get_manifest(game_id)
        if manifest is None or manifest.game_id != game_id:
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
        launcher = manifest.extra_metadata.get("launcher")
        try:
            files_root = _local_path(bdir, "files")
            if not game_dir.is_dir():
                raise ValueError("O diretório original do jogo está indisponível.")
            for entry in manifest.files:
                dest = local_file(game_dir, entry.relative_path)
                backup_file = local_file(files_root, entry.backup_relative_path)
                if not backup_file.is_file() or compute_sha256(backup_file) != entry.sha256:
                    raise ValueError(f"Falha de integridade SHA-256 em {entry.relative_path}")
                originals.append((dest, backup_file))

            added = [local_file(game_dir, rel) for rel in manifest.added_files]
            added = [path for path in added if path.is_file()]
            created_dirs = [
                _local_path(game_dir, rel) for rel in manifest.extra_metadata.get("created_dirs", [])
            ]
            if launcher:
                if launcher_path is None or launcher_path != Path(launcher["path"]):
                    raise ValueError("O arquivo de configuração original do launcher não está disponível.")
                backup_file = local_file(bdir, "launcher.original")
                if compute_sha256(backup_file) != launcher["original_hash"]:
                    raise ValueError("Falha de integridade SHA-256 no backup do launcher.")
                if launcher_path.exists():
                    current_hash = compute_sha256(launcher_path)
                    if current_hash not in (launcher["original_hash"], launcher["applied_hash"]):
                        raise ValueError(
                            "O launcher mudou desde a aplicação. Preserve suas edições e "
                            f"confira o backup original em {backup_file}."
                        )
                originals.append((launcher_path, backup_file))

            if not dry_run:
                self._restore_files(bdir, originals, added)
                for directory in sorted(created_dirs, key=lambda path: len(path.parts), reverse=True):
                    if directory.is_dir() and not any(directory.iterdir()):
                        directory.rmdir()
                if discard:
                    self.discard(game_id)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return RestoreResult(False, [], [], str(exc))

        restored = [entry.relative_path for entry in manifest.files]
        if launcher and launcher_path is not None:
            restored.append(str(launcher_path))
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
                    shutil.copy2(path, before)
                staged[path] = before

            written = []
            try:
                for dest, backup_file in originals:
                    atomic_write(dest, lambda tmp, source=backup_file: shutil.copy2(source, tmp))
                    written.append(dest)
                for target in added:
                    target.unlink()
                    written.append(target)
            except OSError as exc:
                remaining_errors = []
                for path in reversed(written):
                    try:
                        before = staged[path]
                        if before is None:
                            path.unlink(missing_ok=True)
                        else:
                            atomic_write(path, lambda tmp, source=before: shutil.copy2(source, tmp))
                    except OSError as undo_error:
                        remaining_errors.append(str(undo_error))
                if remaining_errors:
                    raise OSError(f"{exc}. A restauração pode ser retomada: {' | '.join(remaining_errors)}") from exc
                raise

    @staticmethod
    def _copy_and_hash(src: Path, norm_rel: str, files_root: Path) -> BackupFileEntry:
        dest = local_file(files_root, norm_rel)
        atomic_write(dest, lambda tmp: shutil.copy2(src, tmp))
        return BackupFileEntry(
            relative_path=norm_rel,
            backup_relative_path=norm_rel,
            sha256=compute_sha256(dest),
            size_bytes=dest.stat().st_size,
        )

    def discard(self, game_id: str) -> None:
        directory = self.game_backup_dir(game_id)
        self.manifest_path(game_id).unlink()
        shutil.rmtree(directory, ignore_errors=True)

    @staticmethod
    def _write_manifest_atomic(manifest_path: Path, manifest: BackupManifest) -> None:
        payload = json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False)
        atomic_write(manifest_path, lambda tmp: tmp.write_text(payload, encoding="utf-8"))
