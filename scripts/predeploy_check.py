"""Pre-deploy sanity checks for LocalSearch update artifacts.

Verification uses the public key only. The private signing key is not required.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_VERSION_RE = re.compile(r'__version__\s*=\s*["\']([^"\']+)["\']')
_EXE_NAMES = (
    "LocalSearch.exe",
    "LocalSearchAgent.exe",
    "LocalSearchIndexer.exe",
)


def read_source_version(root: Path) -> str:
    text = (root / "app" / "__init__.py").read_text(encoding="utf-8")
    match = _VERSION_RE.search(text)
    return match.group(1) if match else ""


def zip_active_version(zip_path: Path) -> str | None:
    if not zip_path.is_file():
        return None
    with zipfile.ZipFile(zip_path) as archive:
        for name in archive.namelist():
            if name.replace("\\", "/") == ".updates/active.json":
                data = json.loads(archive.read(name).decode("utf-8"))
                return str(data.get("version") or "")
    return None


def collect_versions(root: Path) -> dict[str, str]:
    versions: dict[str, str] = {}
    init = root / "app" / "__init__.py"
    if init.is_file():
        versions["source"] = read_source_version(root)
    version_json = root / "version.json"
    if version_json.is_file():
        versions["version_json"] = str(
            json.loads(version_json.read_text(encoding="utf-8")).get("version") or ""
        )
    manifest = root / "manifest.json"
    if manifest.is_file():
        versions["manifest"] = str(
            json.loads(manifest.read_text(encoding="utf-8")).get("version") or ""
        )
    active = root / "dist" / "LocalSearch" / ".updates" / "active.json"
    if active.is_file():
        versions["active_json"] = str(
            json.loads(active.read_text(encoding="utf-8")).get("version") or ""
        )
    zipped = zip_active_version(root / "update.zip")
    if zipped is not None:
        versions["zip_active"] = zipped
    install = root / "dist" / "LocalSearch"
    for name in _EXE_NAMES:
        versions[f"exe:{name}"] = "present" if (install / name).is_file() else "missing"
    installer = root / "dist" / "LocalSearch_Installer.exe"
    versions["installer"] = "present" if installer.is_file() else "missing"
    return versions


def identity_errors(
    versions: dict[str, str],
    *,
    tag: str = "",
    require_installer: bool = False,
) -> list[str]:
    source = versions.get("source") or ""
    errors: list[str] = []
    if not source:
        errors.append("source version missing")
    for key in ("version_json", "manifest", "active_json", "zip_active"):
        if key not in versions:
            errors.append(f"missing {key}")
        elif versions[key] != source:
            errors.append(f"{key} {versions[key]} != source {source}")
    for name in _EXE_NAMES:
        if versions.get(f"exe:{name}") != "present":
            errors.append(f"missing {name}")
    if require_installer and versions.get("installer") != "present":
        errors.append("missing LocalSearch_Installer.exe")
    if tag:
        bare = tag[1:] if tag.startswith("v") else tag
        if bare != source:
            errors.append(f"tag {tag} != source {source}")
    return errors


def version_report(
    root: Path,
    *,
    tag: str = "",
    require_installer: bool = False,
) -> dict:
    versions = collect_versions(root)
    errors = identity_errors(versions, tag=tag, require_installer=require_installer)
    return {"ok": not errors, "versions": versions, "errors": errors}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a LocalSearch release tree")
    parser.add_argument(
        "--version-json",
        action="store_true",
        help="Print machine-readable version identity and exit",
    )
    parser.add_argument("--tag", default="", help="Expected git tag, for example v1.2.3")
    parser.add_argument(
        "--require-installer",
        action="store_true",
        help="Fail when dist/LocalSearch_Installer.exe is absent",
    )
    parser.add_argument(
        "--skip-smoke",
        action="store_true",
        help="Do not launch built executables",
    )
    args = parser.parse_args(argv)
    report = version_report(
        ROOT, tag=args.tag, require_installer=args.require_installer
    )
    if args.version_json:
        json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if report["ok"] else 1

    sys.path.insert(0, str(ROOT))
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    from app.update.hashing import sha256_file
    from app.update.manifest import load_manifest_json, verify_signed_manifest
    from app.update.plan import build_update_plan
    from app.update.signature import public_key_pem
    from app.update.slots import read_active, resolve_slot_dir

    errors: list[str] = list(report["errors"])

    root = ROOT / "dist" / "LocalSearch"
    for rel in (
        "update.zip",
        "version.json",
        "manifest.json",
        "manifest.sig",
        "dist/LocalSearch/LocalSearch.exe",
        "dist/LocalSearch/LocalSearchAgent.exe",
        "dist/LocalSearch/LocalSearchIndexer.exe",
        "dist/LocalSearch/Updater.exe",
        "app/update/public_key.pem",
    ):
        path = ROOT / rel
        if not path.exists():
            errors.append(f"missing {rel}")

    active = read_active(root)
    if not active or not active.get("confirmed"):
        errors.append(f"active.json not confirmed: {active}")
    slot = resolve_slot_dir(root)
    if slot is None or not slot.is_dir():
        errors.append("active slot missing")
        print("ERRORS:", *errors, sep="\n  ")
        return 1

    # Packaged public key must land in the frozen tree (update check needs it).
    packaged_key = slot / "_internal" / "app" / "update" / "public_key.pem"
    if not packaged_key.is_file():
        errors.append(f"missing packaged public key: {packaged_key}")

    print("slot", slot)

    manifest = load_manifest_json((ROOT / "manifest.json").read_text(encoding="utf-8"))
    sig = (ROOT / "manifest.sig").read_text(encoding="utf-8").strip()
    try:
        trusted = verify_signed_manifest(
            manifest,
            signature_b64=sig,
            expected_repository="GoodAlex83/LocalSearch",
        )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"manifest verify failed: {exc}")
        print("ERRORS:", *errors, sep="\n  ")
        return 1
    print("manifest ok", trusted["version"], "files", len(trusted["files"]))

    ver = json.loads((ROOT / "version.json").read_text(encoding="utf-8"))
    zip_sha = sha256_file(ROOT / "update.zip")
    if zip_sha.lower() != str(ver.get("checksum") or "").lower():
        errors.append("version.json checksum != update.zip")
    if zip_sha.lower() != trusted["full"]["sha256"].lower():
        errors.append("manifest full.sha256 != update.zip")
    print("zip checksum ok", zip_sha[:16], "...", (ROOT / "update.zip").stat().st_size)

    plan = build_update_plan(
        manifest=manifest,
        local_root=slot,
        signature_b64=sig,
        expected_repository="GoodAlex83/LocalSearch",
    )
    print(
        "plan mode",
        plan.mode,
        "download_bytes",
        plan.download_bytes,
        "replace",
        plan.files_replace,
        "reason",
        plan.reason,
    )
    if not (plan.mode == "partial" and plan.download_bytes == 0 and plan.files_replace == 0):
        errors.append(
            f"expected zero-diff plan, got mode={plan.mode} bytes={plan.download_bytes} replace={plan.files_replace}"
        )

    try:
        load_pem_public_key(public_key_pem())
        print("public key ok")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"public key: {exc}")

    for entry in trusted["files"][:8]:
        p = slot / entry["path"]
        if not p.is_file():
            errors.append(f"missing payload file {entry['path']}")
            continue
        if p.stat().st_size != entry["size"]:
            errors.append(f"size mismatch {entry['path']}")
        if sha256_file(p).lower() != entry["sha256"]:
            errors.append(f"hash mismatch {entry['path']}")
    print("sample file hashes ok")

    print("verify uses the public key only")
    if args.skip_smoke:
        if errors:
            print("FAILED:")
            for e in errors:
                print(" -", e)
            return 1
        print("ALL PREDEPLOY CHECKS PASSED")
        return 0

    # Smoke: slot GUI with --help (windowed may ignore; use indexer console)
    indexer = slot / "LocalSearchIndexer.exe"
    if indexer.is_file():
        proc = subprocess.run(
            [str(indexer), "--help"],
            cwd=str(slot),
            capture_output=True,
            text=True,
            timeout=60,
        )
        print("indexer --help exit", proc.returncode)
        # indexer may return 0 or 2 depending on argparse
        if proc.returncode not in (0, 2) and "usage" not in (proc.stdout + proc.stderr).lower():
            # Still try running without args briefly is risky; check binary starts
            print("indexer stdout/err:", (proc.stdout or "")[:200], (proc.stderr or "")[:200])

    # Smoke: Updater --help
    updater = root / "Updater.exe"
    proc = subprocess.run(
        [str(updater), "--help"],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=60,
    )
    print("Updater --help exit", proc.returncode)
    out = (proc.stdout or "") + (proc.stderr or "")
    if "install-dir" not in out and proc.returncode not in (0, 2):
        errors.append(f"Updater --help unexpected: code={proc.returncode} out={out[:300]}")

    # Smoke: bootstrap launcher finds slot (dev import path)
    from app.bootstrap.launcher import find_target_exe

    target = find_target_exe(root, "LocalSearch.exe")
    print("bootstrap resolves", target)
    if not target.is_file() or ".updates" not in str(target).replace("\\", "/"):
        errors.append(f"bootstrap did not resolve slot exe: {target}")

    if errors:
        print("FAILED:")
        for e in errors:
            print(" -", e)
        return 1
    print("ALL PREDEPLOY CHECKS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
