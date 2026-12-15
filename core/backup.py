"""Transactional SHA-256 backup and one-click restore for game files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
        return self.backups_dir / game_id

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
    ) -> BackupManifest:
        """Create or update a transactional snapshot before modifying game files.

        If a baseline backup already exists, original file snapshots are preserved
        and only newly introduced `added_rel_paths` are appended.
        """
        bdir = self.game_backup_dir(game_id)
        files_root = bdir / "files"
        files_root.mkdir(parents=True, exist_ok=True)

        existing = self.get_manifest(game_id)
        if existing is not None:
            known_orig = {f.relative_path for f in existing.files}
            for rel in target_rel_paths:
                norm_rel = Path(rel).as_posix()
                if norm_rel in known_orig or norm_rel in existing.added_files:
                    continue
                src = game_dir / norm_rel
                if src.exists() and src.is_file():
                    entry = self._copy_and_hash(src, norm_rel, files_root)
                    existing.files.append(entry)
                    known_orig.add(norm_rel)

            for rel in added_rel_paths:
                norm_rel = Path(rel).as_posix()
                if norm_rel not in known_orig and norm_rel not in existing.added_files:
                    existing.added_files.append(norm_rel)
            if extra_metadata:
                existing.extra_metadata.update(extra_metadata)
            self._write_manifest_atomic(self.manifest_path(game_id), existing)
            return existing

        entries: list[BackupFileEntry] = []
        clean_added: list[str] = []
        backed_up_set: set[str] = set()

        for rel in target_rel_paths:
            norm_rel = Path(rel).as_posix()
            src = game_dir / norm_rel
            if src.exists() and src.is_file() and norm_rel not in backed_up_set:
                entries.append(self._copy_and_hash(src, norm_rel, files_root))
                backed_up_set.add(norm_rel)

        for rel in added_rel_paths:
            norm_rel = Path(rel).as_posix()
            if norm_rel not in backed_up_set and norm_rel not in clean_added:
                src = game_dir / norm_rel
                if src.exists() and src.is_file():
                    entries.append(self._copy_and_hash(src, norm_rel, files_root))
                    backed_up_set.add(norm_rel)
                else:
                    clean_added.append(norm_rel)

        manifest = BackupManifest(
            game_id=game_id,
            game_name=game_name,
            game_dir=str(game_dir),
            created_at=datetime.now(timezone.utc).isoformat(),
            files=entries,
            added_files=clean_added,
            extra_metadata=extra_metadata or {},
        )
        self._write_manifest_atomic(self.manifest_path(game_id), manifest)
        return manifest

    def restore_original(self, game_id: str, dry_run: bool = False) -> RestoreResult:
        """Verify SHA-256 hashes, restore original files, and remove injected files."""
        manifest = self.get_manifest(game_id)
        if manifest is None:
            return RestoreResult(
                success=False,
                restored_files=[],
                removed_files=[],
                message=f"Nenhum backup encontrado para '{game_id}'.",
            )

        bdir = self.game_backup_dir(game_id)
        files_root = bdir / "files"
        game_dir = Path(manifest.game_dir)

        # Verify integrity of all backed-up files first
        for entry in manifest.files:
            backup_file = files_root / entry.backup_relative_path
            if not backup_file.exists():
                return RestoreResult(
                    success=False,
                    restored_files=[],
                    removed_files=[],
                    message=f"Arquivo de backup ausente: {entry.relative_path}",
                )
            actual_hash = compute_sha256(backup_file)
            if actual_hash != entry.sha256:
                return RestoreResult(
                    success=False,
                    restored_files=[],
                    removed_files=[],
                    message=f"Falha de integridade SHA-256 em {entry.relative_path}",
                )

        restored: list[str] = []
        removed: list[str] = []

        for entry in manifest.files:
            dest = game_dir / entry.relative_path
            backup_file = files_root / entry.backup_relative_path
            if not dry_run:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_file, dest)
            restored.append(entry.relative_path)

        for added_rel in manifest.added_files:
            target = game_dir / added_rel
            if target.exists() and target.is_file():
                if not dry_run:
                    target.unlink()
                removed.append(added_rel)

        if not dry_run:
            shutil.rmtree(bdir, ignore_errors=True)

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
    def _copy_and_hash(src: Path, norm_rel: str, files_root: Path) -> BackupFileEntry:
        dest = files_root / norm_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        sha = compute_sha256(src)
        return BackupFileEntry(
            relative_path=norm_rel,
            backup_relative_path=norm_rel,
            sha256=sha,
            size_bytes=src.stat().st_size,
        )

    @staticmethod
    def _write_manifest_atomic(manifest_path: Path, manifest: BackupManifest) -> None:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = manifest_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, manifest_path)
