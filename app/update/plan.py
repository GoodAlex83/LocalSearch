"""Compare local install to signed manifest and choose partial vs full download."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app.update.hashing import sha256_file
from app.update.manifest import verify_signed_manifest
from app.update.paths import normalize_rel_path
from app.update.slots import is_user_path, list_dist_files


@dataclass
class FileNeed:
    path: str
    size: int
    sha256: str
    url: str
    reason: str  # missing | changed | corrupt | local | full


# Download stays on disk, the unpacked tree is extracted beside it, and a
# staging copy exists until the slot is switched. 64 MiB is spare margin.
_DISK_MARGIN = 64 * 1024 * 1024


def required_free_bytes(download_bytes: int, unpacked_bytes: int) -> int:
    """Bytes that must be free before an update starts."""
    download = max(0, int(download_bytes))
    unpacked = max(download, int(unpacked_bytes))
    return download + unpacked + unpacked + _DISK_MARGIN


@dataclass
class UpdatePlan:
    version: str
    mode: str  # partial | full
    manifest: dict
    to_fetch: list[FileNeed] = field(default_factory=list)
    to_copy_local: list[FileNeed] = field(default_factory=list)
    download_bytes: int = 0
    full_bytes: int = 0
    files_total: int = 0
    files_replace: int = 0
    files_delete: int = 0
    reason: str = ""

    def summary_uk(self) -> str:
        mode_uk = "Часткове" if self.mode == "partial" else "Повне"
        mb = self.download_bytes / (1024 * 1024)
        return (
            f"Тип: {mode_uk}\n"
            f"Файлів до оновлення: {self.files_replace}\n"
            f"Файлів до очищення (старий слот): {self.files_delete}\n"
            f"Обсяг завантаження: {mb:.1f} МБ ({self.download_bytes} байт)"
        )


def _local_matches(path: Path, size: int, digest: str) -> bool:
    if not path.is_file():
        return False
    try:
        if path.stat().st_size != size:
            return False
        return sha256_file(path).lower() == digest.lower()
    except OSError:
        return False


def build_update_plan(
    *,
    manifest: dict,
    local_root: Path | str,
    signature_b64: str | None = None,
    expected_repository: str | None = None,
    force_full: bool = False,
) -> UpdatePlan:
    """Build download plan against files under local_root (active slot or flat install)."""
    trusted = verify_signed_manifest(
        manifest,
        expected_repository=expected_repository,
        signature_b64=signature_b64,
    )
    root = Path(local_root)
    remote_files = [
        f for f in trusted["files"] if not is_user_path(normalize_rel_path(f["path"]))
    ]
    full_bytes = int(trusted["full"]["size"])

    changed: list[FileNeed] = []
    unchanged: list[FileNeed] = []
    for entry in remote_files:
        rel = normalize_rel_path(entry["path"])
        local = root / Path(*rel.split("/"))
        need = FileNeed(
            path=rel,
            size=int(entry["size"]),
            sha256=str(entry["sha256"]).lower(),
            url=str(entry["url"]),
            reason="local",
        )
        if not local.is_file():
            need.reason = "missing"
            changed.append(need)
        elif local.stat().st_size != need.size:
            need.reason = "changed"
            changed.append(need)
        elif sha256_file(local).lower() != need.sha256:
            need.reason = "corrupt"
            changed.append(need)
        else:
            unchanged.append(need)

    local_paths = set(list_dist_files(root)) if root.is_dir() else set()
    remote_paths = {normalize_rel_path(f["path"]) for f in remote_files}
    delete_count = len(local_paths - remote_paths)

    # Unique blobs to download for partial
    by_hash: dict[str, FileNeed] = {}
    for item in changed:
        by_hash.setdefault(item.sha256, item)
    unique_fetch = list(by_hash.values())
    partial_bytes = sum(item.size for item in unique_fetch)

    use_full = bool(force_full)
    reason = "forced" if force_full else ""
    if not use_full:
        if not root.is_dir() or (not changed and not unchanged):
            use_full = True
            reason = "empty or missing local tree"
        elif partial_bytes >= full_bytes:
            use_full = True
            reason = "full zip smaller or equal"
        else:
            reason = "partial smaller than full zip"

    if use_full:
        to_fetch = [
            FileNeed(
                path="update.zip",
                size=full_bytes,
                sha256=str(trusted["full"]["sha256"]).lower(),
                url=str(trusted["full"]["url"]),
                reason="full",
            )
        ]
        return UpdatePlan(
            version=str(trusted["version"]),
            mode="full",
            manifest=trusted,
            to_fetch=to_fetch,
            to_copy_local=[],
            download_bytes=full_bytes,
            full_bytes=full_bytes,
            files_total=len(remote_files),
            files_replace=len(remote_files),
            files_delete=delete_count,
            reason=reason or "full",
        )

    return UpdatePlan(
        version=str(trusted["version"]),
        mode="partial",
        manifest=trusted,
        to_fetch=unique_fetch,
        to_copy_local=unchanged,
        download_bytes=partial_bytes,
        full_bytes=full_bytes,
        files_total=len(remote_files),
        files_replace=len(changed),
        files_delete=delete_count,
        reason=reason,
    )


def plan_to_dict(plan: UpdatePlan) -> dict:
    return {
        "version": plan.version,
        "mode": plan.mode,
        "download_bytes": plan.download_bytes,
        "full_bytes": plan.full_bytes,
        "files_total": plan.files_total,
        "files_replace": plan.files_replace,
        "files_delete": plan.files_delete,
        "reason": plan.reason,
        "to_fetch": [item.__dict__ for item in plan.to_fetch],
        "to_copy_local": [item.__dict__ for item in plan.to_copy_local],
        "manifest": plan.manifest,
    }


def load_trusted_plan(
    data: dict,
    *,
    local_root: Path,
    expected_repository: str | None = None,
) -> UpdatePlan:
    """Rebuild a plan from the signed manifest. Ignore URLs stored in plan.json."""
    manifest = dict(data.get("manifest") or {})
    signature = str(manifest.get("_manifest_sig") or manifest.get("signature") or "")
    return build_update_plan(
        manifest=manifest,
        local_root=local_root,
        signature_b64=signature or None,
        expected_repository=expected_repository
        or str(manifest.get("repository") or "")
        or None,
    )


def plan_from_dict(data: dict) -> UpdatePlan:
    return UpdatePlan(
        version=str(data["version"]),
        mode=str(data["mode"]),
        manifest=dict(data["manifest"]),
        to_fetch=[FileNeed(**x) for x in data.get("to_fetch") or []],
        to_copy_local=[FileNeed(**x) for x in data.get("to_copy_local") or []],
        download_bytes=int(data.get("download_bytes") or 0),
        full_bytes=int(data.get("full_bytes") or 0),
        files_total=int(data.get("files_total") or 0),
        files_replace=int(data.get("files_replace") or 0),
        files_delete=int(data.get("files_delete") or 0),
        reason=str(data.get("reason") or ""),
    )
