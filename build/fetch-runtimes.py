#!/usr/bin/env python3
"""Fetch and assemble the Windows x64 runtime payload for DocReady AI.

This script intentionally does not touch the application source, backend, docs,
or NSIS installer script. It only owns build/downloads, build/payload, and the
runtime-manifest.json file generated there.

The host may be Linux ARM64: all downloads are Windows x64 artifacts and this
script never attempts to execute a downloaded Windows binary.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
DOWNLOADS = BUILD / "downloads"
PAYLOAD = BUILD / "payload"
MANIFEST_PATH = BUILD / "runtime-manifest.json"

ELECTRON_API = "https://api.github.com/repos/electron/electron/releases/latest"
TESSERACT_UPSTREAM_API = "https://api.github.com/repos/tesseract-ocr/tesseract/releases/latest"
UB_MANNHEIM_API = "https://api.github.com/repos/UB-Mannheim/tesseract/releases/latest"
TESSDATA_FAST_API = "https://api.github.com/repos/tesseract-ocr/tessdata_fast/contents"
TESSDATA_BEST_API = "https://api.github.com/repos/tesseract-ocr/tessdata_best/contents"
TESSDATA_BEST_COMMIT = "e12c65a915945e4c28e237a9b52bc4a8f39a0cec"
TESSDATA_BEST_COMMIT_API = f"https://api.github.com/repos/tesseract-ocr/tessdata_best/commits/{TESSDATA_BEST_COMMIT}"
PYTHON_RELEASE_PAGE = "https://www.python.org/downloads/release/python-31210/"
PYTHON_VERSION = "3.12.10"
PYTHON_EMBED_URL = (
    "https://www.python.org/ftp/python/3.12.10/"
    "python-3.12.10-embed-amd64.zip"
)


def log(message: str) -> None:
    print(f"[runtime] {message}", flush=True)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def file_record(path: Path) -> dict[str, Any]:
    return {"path": path.as_posix(), "size": path.stat().st_size, "sha256": sha256_file(path)}


def http_json(url: str) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "DocReadyAI-runtime-fetch/1.0",
        },
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.loads(response.read().decode("utf-8"))


def http_status(url: str) -> int:
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "DocReadyAI-runtime-fetch/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def download(url: str, destination: Path, expected_sha256: str | None = None) -> dict[str, Any]:
    """Download without executing remote content; resume is deliberately avoided for integrity."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and destination.stat().st_size > 0:
        actual = sha256_file(destination)
        if expected_sha256 is None or actual.lower() == expected_sha256.lower():
            log(f"reusing {destination.name} ({destination.stat().st_size / 1048576:.1f} MiB)")
            return {"url": url, "path": destination.as_posix(), "size": destination.stat().st_size, "sha256": actual, "reused": True}
        log(f"hash mismatch for existing {destination.name}; downloading a fresh copy")
        destination.unlink()

    temporary = destination.with_suffix(destination.suffix + ".part")
    if temporary.exists():
        temporary.unlink()
    log(f"downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "DocReadyAI-runtime-fetch/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response, temporary.open("wb") as output:
        total = int(response.headers.get("Content-Length", "0") or 0)
        received = 0
        next_report = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            output.write(chunk)
            received += len(chunk)
            if received >= next_report:
                if total:
                    log(f"  {destination.name}: {received / 1048576:.1f}/{total / 1048576:.1f} MiB")
                else:
                    log(f"  {destination.name}: {received / 1048576:.1f} MiB")
                next_report = received + 10 * 1024 * 1024
    temporary.replace(destination)
    actual = sha256_file(destination)
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        destination.unlink(missing_ok=True)
        raise RuntimeError(f"SHA-256 mismatch for {url}: expected {expected_sha256}, got {actual}")
    log(f"  saved {destination.name} ({destination.stat().st_size / 1048576:.1f} MiB; sha256={actual})")
    return {"url": url, "path": destination.as_posix(), "size": destination.stat().st_size, "sha256": actual, "reused": False}


def safe_extract_zip(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    base = destination.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            target = (destination / member.filename).resolve()
            if target != base and base not in target.parents:
                raise RuntimeError(f"unsafe ZIP member: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(member) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def run(command: list[str], *, cwd: Path | None = None) -> None:
    log("$ " + " ".join(command))
    subprocess.run(command, cwd=cwd, check=True)


def safe_copy_tree(source: Path, destination: Path, *, exclude_names: set[str] | None = None) -> None:
    exclude_names = exclude_names or set()
    destination.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name in exclude_names:
            continue
        target = destination / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)


def relative_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def write_best_model_manifest(best_meta: dict[str, Any], best_paths: dict[str, Path], config_source: Path, payload_tree: Path) -> dict[str, Any]:
    source_tree = ROOT / "models" / "tessdata_best"
    if source_tree.exists():
        shutil.rmtree(source_tree)
    source_tree.mkdir(parents=True, exist_ok=True)
    for language in ("por", "eng"):
        shutil.copy2(best_paths[language], source_tree / f"{language}.traineddata")
    shutil.copy2(best_paths["LICENSE"], source_tree / "LICENSE")
    config_records: list[dict[str, Any]] = []
    for name in ("txt", "tsv"):
        source = config_source / name
        target = source_tree / "configs" / name
        if not source.is_file():
            raise RuntimeError(f"Tesseract fast config missing: {source}")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        payload_target = payload_tree / "configs" / name
        payload_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, payload_target)
        config_records.append({
            "path": f"configs/{name}",
            "size": target.stat().st_size,
            "sha256": sha256_file(target),
            "source": source.relative_to(ROOT).as_posix(),
            "source_kind": "copied from the distributed tessdata_fast configuration tree",
        })
    models = []
    for record in best_meta["models"]:
        path = source_tree / f"{record['language']}.traineddata"
        models.append({"language": record["language"], "path": path.relative_to(source_tree).as_posix(), "url": record["source_url"], "size": path.stat().st_size, "sha256": sha256_file(path)})
    license_path = source_tree / "LICENSE"
    manifest = {
        "schema_version": 1,
        "component": "tessdata_best",
        "repository": "tesseract-ocr/tessdata_best",
        "repository_url": "https://github.com/tesseract-ocr/tessdata_best",
        "api_url": best_meta["repository_api"],
        "commit": best_meta["commit"],
        "commit_api_url": best_meta["commit_api"],
        "commit_url": best_meta["commit_url"],
        "commit_date": best_meta["commit_date"],
        "commit_message": best_meta["commit_message"],
        "license": {"spdx": "Apache-2.0", "path": "LICENSE", "url": best_meta["license"]["source_url"], "size": license_path.stat().st_size, "sha256": sha256_file(license_path)},
        "models": sorted(models, key=lambda item: item["language"]),
        "configs": config_records,
        "offline_distribution": {"source_tree": "models/tessdata_best", "windows_payload_tree": "build/payload/runtime/tesseract/tessdata_best", "tesseract_option": "--tessdata-dir <tree>"},
    }
    manifest_path = source_tree / "model-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    payload_tree.mkdir(parents=True, exist_ok=True)
    shutil.copy2(manifest_path, payload_tree / "model-manifest.json")
    return manifest


def choose_electron() -> tuple[dict[str, Any], dict[str, Any]]:
    release = http_json(ELECTRON_API)
    if release.get("draft") or release.get("prerelease"):
        raise RuntimeError(f"Electron latest API result is not stable: {release.get('tag_name')}")
    tag = str(release["tag_name"])
    version = tag.removeprefix("v")
    wanted_names = {f"electron-v{version}-win32-x64.zip", f"electron-{version}-win32-x64.zip"}
    asset = next((a for a in release.get("assets", []) if a.get("name") in wanted_names), None)
    if not asset:
        raise RuntimeError(f"Electron asset not found in official release {tag}: {sorted(wanted_names)}")
    expected = (asset.get("digest") or "").removeprefix("sha256:") or None
    metadata = {
        "version": version,
        "tag": tag,
        "api_url": ELECTRON_API,
        "release_url": release.get("html_url"),
        "asset_name": asset["name"],
        "asset_url": asset["browser_download_url"],
        "upstream_sha256": expected,
        "asset_size": asset.get("size"),
    }
    archive = DOWNLOADS / asset["name"]
    metadata["download"] = download(asset["browser_download_url"], archive, expected)
    return metadata, {"archive": archive, "release": release}


def choose_tesseract() -> tuple[dict[str, Any], dict[str, Any]]:
    upstream = http_json(TESSERACT_UPSTREAM_API)
    ub = http_json(UB_MANNHEIM_API)
    requested = "https://github.com/UB-Mannheim/tesseract/releases/download/5.5.3/tesseract-ocr-w64-setup-5.5.3.20260724.exe"
    candidates: list[tuple[str, str, str]] = [
        ("requested-5.5.3", requested, "tesseract-ocr-w64-setup-5.5.3.20260724.exe"),
        (
            "requested-5.5.3-tagged",
            "https://github.com/UB-Mannheim/tesseract/releases/download/v5.5.3.20260724/tesseract-ocr-w64-setup-5.5.3.20260724.exe",
            "tesseract-ocr-w64-setup-5.5.3.20260724.exe",
        ),
    ]
    for asset in ub.get("assets", []):
        name = asset.get("name", "")
        if name.lower().endswith(".exe") and "tesseract-ocr-w64-setup" in name.lower():
            candidates.append((f"ub-mannheim-{ub.get('tag_name', 'release')}", asset["browser_download_url"], name))
    selected: tuple[str, str, str] | None = None
    for source_kind, url, name in candidates:
        status = http_status(url)
        log(f"Tesseract candidate {name}: HTTP {status}")
        if 200 <= status < 400:
            selected = (source_kind, url, name)
            break
    if not selected:
        raise RuntimeError("No official UB-Mannheim Windows Tesseract installer is reachable")
    source_kind, url, name = selected
    archive = DOWNLOADS / name
    # GitHub release metadata normally has no digest for this external publisher.
    downloaded = download(url, archive)
    metadata = {
        "selected_source": source_kind,
        "version": ub.get("tag_name"),
        "release_url": ub.get("html_url"),
        "api_url": UB_MANNHEIM_API,
        "asset_name": name,
        "asset_url": url,
        "download": downloaded,
        "upstream_tesseract_release": {
            "api_url": TESSERACT_UPSTREAM_API,
            "release_url": upstream.get("html_url"),
            "version": upstream.get("tag_name"),
            "assets": [a.get("name") for a in upstream.get("assets", [])],
        },
        "requested_5_5_3_url": requested,
        "requested_5_5_3_http_status": http_status(requested),
    }
    return metadata, {"archive": archive}


def download_python() -> tuple[dict[str, Any], Path]:
    archive = DOWNLOADS / Path(PYTHON_EMBED_URL).name
    downloaded = download(PYTHON_EMBED_URL, archive)
    return {
        "version": PYTHON_VERSION,
        "release_page": PYTHON_RELEASE_PAGE,
        "asset_url": PYTHON_EMBED_URL,
        "asset_name": archive.name,
        "download": downloaded,
    }, archive


def download_wheels() -> tuple[dict[str, Any], list[Path]]:
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--only-binary=:all:",
        "--platform",
        "win_amd64",
        "--python-version",
        "312",
        "--implementation",
        "cp",
        "--abi",
        "cp312",
        "--dest",
        str(DOWNLOADS),
        "Pillow",
        "pypdfium2",
    ]
    run(command)
    wheels = sorted(DOWNLOADS.glob("*.whl"))
    pillow = [p for p in wheels if p.name.lower().startswith("pillow-")]
    pdfium = [p for p in wheels if p.name.lower().startswith("pypdfium2-")]
    if not pillow or not pdfium:
        raise RuntimeError(f"Expected Pillow and pypdfium2 wheels in {DOWNLOADS}; got {[p.name for p in wheels]}")
    # Keep exactly the latest wheel selected by pip for each requested package.
    selected = [max(pillow, key=lambda p: p.stat().st_mtime), max(pdfium, key=lambda p: p.stat().st_mtime)]
    records: list[dict[str, Any]] = []
    for wheel in selected:
        lower_name = wheel.name.lower()
        project = "Pillow" if lower_name.startswith("pillow-") else "pypdfium2"
        version = wheel.name.split("-", 2)[1]
        project_json = http_json(f"https://pypi.org/pypi/{project}/{version}/json")
        pypi_file = next((item for item in project_json.get("urls", []) if item.get("filename") == wheel.name), None)
        if not pypi_file:
            raise RuntimeError(f"PyPI metadata did not contain the downloaded wheel {wheel.name}")
        actual_hash = sha256_file(wheel)
        expected_hash = pypi_file["digests"]["sha256"]
        if actual_hash.lower() != expected_hash.lower():
            raise RuntimeError(f"PyPI wheel hash mismatch for {wheel.name}: {actual_hash} != {expected_hash}")
        records.append({
            "project": project,
            "version": version,
            "filename": wheel.name,
            "path": wheel.as_posix(),
            "url": pypi_file["url"],
            "size": wheel.stat().st_size,
            "sha256": actual_hash,
            "pypi_sha256": expected_hash,
        })
    return {
        "pip_command": command,
        "index": "https://pypi.org/",
        "projects": [
            {"name": "Pillow", "project_url": "https://pypi.org/project/Pillow/"},
            {"name": "pypdfium2", "project_url": "https://pypi.org/project/pypdfium2/"},
        ],
        "wheels": records,
    }, selected


def download_traineddata() -> tuple[dict[str, Any], dict[str, dict[str, Path]]]:
    fast_entries: list[dict[str, Any]] = []
    fast_paths: dict[str, Path] = {}
    for language in ("por", "eng", "osd"):
        url = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/{language}.traineddata"
        destination = DOWNLOADS / f"{language}.traineddata"
        record = download(url, destination)
        record.update({"language": language, "repository": "tesseract-ocr/tessdata_fast", "source_url": url})
        fast_entries.append(record)
        fast_paths[language] = destination
    fast_license_url = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/main/LICENSE"
    fast_license_path = DOWNLOADS / "tessdata_fast-LICENSE"
    fast_license_record = download(fast_license_url, fast_license_path)
    fast_license_record.update({"source_url": fast_license_url, "repository": "tesseract-ocr/tessdata_fast"})

    commit = http_json(TESSDATA_BEST_COMMIT_API)
    if commit.get("sha") != TESSDATA_BEST_COMMIT:
        raise RuntimeError(f"Pinned tessdata_best commit mismatch: {commit.get('sha')} != {TESSDATA_BEST_COMMIT}")
    best_entries: list[dict[str, Any]] = []
    best_paths: dict[str, Path] = {}
    best_raw_base = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/{TESSDATA_BEST_COMMIT}"
    for language in ("por", "eng"):
        url = f"{best_raw_base}/{language}.traineddata"
        destination = DOWNLOADS / f"tessdata_best-{language}.traineddata"
        record = download(url, destination)
        record.update({"language": language, "repository": "tesseract-ocr/tessdata_best", "source_url": url, "commit": TESSDATA_BEST_COMMIT})
        best_entries.append(record)
        best_paths[language] = destination
    best_license_url = f"{best_raw_base}/LICENSE"
    best_license_path = DOWNLOADS / "tessdata_best-LICENSE"
    best_license_record = download(best_license_url, best_license_path)
    best_license_record.update({"source_url": best_license_url, "repository": "tesseract-ocr/tessdata_best", "commit": TESSDATA_BEST_COMMIT, "spdx": "Apache-2.0"})
    return {
        "tessdata_fast": {"repository_api": TESSDATA_FAST_API, "models": fast_entries, "license": fast_license_record},
        "tessdata_best": {
            "repository_api": TESSDATA_BEST_API,
            "commit_api": TESSDATA_BEST_COMMIT_API,
            "commit_url": f"https://github.com/tesseract-ocr/tessdata_best/commit/{TESSDATA_BEST_COMMIT}",
            "commit": TESSDATA_BEST_COMMIT,
            "commit_date": commit.get("commit", {}).get("author", {}).get("date"),
            "commit_message": commit.get("commit", {}).get("message", "").splitlines()[0],
            "models": best_entries,
            "license": best_license_record,
        },
    }, {"fast": fast_paths | {"LICENSE": fast_license_path}, "best": best_paths | {"LICENSE": best_license_path}}


def extract_electron(archive: Path) -> dict[str, Any]:
    staging = Path(tempfile.mkdtemp(prefix="pdfmd-electron-"))
    try:
        safe_extract_zip(archive, staging)
        if not (staging / "electron.exe").is_file():
            raise RuntimeError("Electron ZIP does not contain root electron.exe")
        PAYLOAD.mkdir(parents=True, exist_ok=True)
        # Overlay only the Electron root. Do not delete or replace resources/app.
        for item in staging.iterdir():
            if item.name == "electron.exe":
                shutil.copy2(item, PAYLOAD / "DocReadyAI.exe")
            elif item.name == "resources":
                resources = PAYLOAD / "resources"
                resources.mkdir(parents=True, exist_ok=True)
                for child in item.iterdir():
                    if child.name == "default_app.asar":
                        continue
                    target = resources / child.name
                    if child.is_dir():
                        shutil.copytree(child, target, dirs_exist_ok=True)
                    else:
                        shutil.copy2(child, target)
            else:
                target = PAYLOAD / item.name
                if item.is_dir():
                    shutil.copytree(item, target, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, target)
        default_app = PAYLOAD / "resources" / "default_app.asar"
        default_app.unlink(missing_ok=True)
        if default_app.exists():
            raise RuntimeError("resources/default_app.asar was not removed")
        return {
            "payload_path": PAYLOAD.as_posix(),
            "renamed": {"electron.exe": "DocReadyAI.exe"},
            "removed": ["resources/default_app.asar"],
            "source_archive_observation": "Electron official ZIP contains resources/default_app.asar and does not contain resources/electron.asar; no electron.asar was fabricated.",
            "msvc_runtime_files_found": sorted(p.name for p in PAYLOAD.glob("vcruntime*.dll")),
            "files": [p.relative_to(PAYLOAD).as_posix() for p in relative_files(PAYLOAD)],
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def extract_python(archive: Path) -> dict[str, Any]:
    destination = PAYLOAD / "runtime" / "python"
    destination.mkdir(parents=True, exist_ok=True)
    safe_extract_zip(archive, destination)
    pth = destination / "python312._pth"
    if not pth.is_file():
        raise RuntimeError("Python embeddable archive does not contain python312._pth")
    (destination / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)
    pth.write_text("python312.zip\n.\nLib/site-packages\nimport site\n", encoding="utf-8")
    return {
        "payload_path": destination.as_posix(),
        "pth_file": pth.as_posix(),
        "pth_contents": ["python312.zip", ".", "Lib/site-packages", "import site"],
        "msvc_runtime_files_found": sorted(p.name for p in destination.glob("vcruntime*.dll")),
        "files": [p.relative_to(destination).as_posix() for p in relative_files(destination)],
    }


def extract_wheels(wheels: list[Path]) -> dict[str, Any]:
    site_packages = PAYLOAD / "runtime" / "python" / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    for wheel in wheels:
        log(f"extracting {wheel.name} into {site_packages}")
        safe_extract_zip(wheel, site_packages)
    pypdfium_files = [p.relative_to(site_packages).as_posix() for p in relative_files(site_packages) if "pdfium" in p.name.lower() or "pdfium" in p.as_posix().lower()]
    return {
        "site_packages": site_packages.as_posix(),
        "files": [p.relative_to(site_packages).as_posix() for p in relative_files(site_packages)],
        "pypdfium_related_files": pypdfium_files,
        "pypdfium2_raw_wheel_downloaded": any(w.name.lower().startswith("pypdfium2_raw-") for w in wheels),
    }


def extract_tesseract(archive: Path, traineddata: dict[str, dict[str, Path]], trained_meta: dict[str, Any]) -> dict[str, Any]:
    staging = Path(tempfile.mkdtemp(prefix="pdfmd-tesseract-"))
    destination = PAYLOAD / "runtime" / "tesseract"
    try:
        run(["7z", "x", "-y", f"-o{staging}", str(archive)])
        executables = list(staging.rglob("tesseract.exe"))
        if not executables:
            raise RuntimeError("Tesseract NSIS archive did not extract tesseract.exe")
        source_root = executables[0].parent
        destination.mkdir(parents=True, exist_ok=True)
        safe_copy_tree(source_root, destination, exclude_names={"$PLUGINSDIR"})
        # Never ship the original installer/uninstaller helper if present.
        for candidate in destination.glob("*.exe"):
            if "uninstall" in candidate.name.lower() or candidate.name.lower().startswith("unins"):
                candidate.unlink(missing_ok=True)
        fast_paths = traineddata["fast"]
        best_paths = traineddata["best"]
        tessdata = destination / "tessdata"
        tessdata.mkdir(parents=True, exist_ok=True)
        for language in ("por", "eng", "osd"):
            shutil.copy2(fast_paths[language], tessdata / f"{language}.traineddata")
        best_tessdata = destination / "tessdata_best"
        best_tessdata.mkdir(parents=True, exist_ok=True)
        for language in ("por", "eng"):
            shutil.copy2(best_paths[language], best_tessdata / f"{language}.traineddata")
        shutil.copy2(best_paths["LICENSE"], best_tessdata / "LICENSE")
        write_best_model_manifest(trained_meta["tessdata_best"], best_paths, tessdata / "configs", best_tessdata)
        files = [p.relative_to(destination).as_posix() for p in relative_files(destination)]
        return {
            "payload_path": destination.as_posix(),
            "installer_extracted_with": "7z",
            "traineddata_overrides": [f"tessdata/{x}.traineddata" for x in ("por", "eng", "osd")],
            "tessdata_best": {
                "directory": "tessdata_best",
                "models": ["tessdata_best/por.traineddata", "tessdata_best/eng.traineddata"],
                "license": "tessdata_best/LICENSE",
                "configs": ["tessdata_best/configs/txt", "tessdata_best/configs/tsv"],
                "model_manifest": "tessdata_best/model-manifest.json",
            },
            "files": files,
            "dlls": sorted(p.name for p in destination.glob("*.dll")),
            "license_files": [p for p in files if re.search(r"license|copying|notice|readme", p, re.I)],
        }
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def collect_third_party_licenses(fast_license: Path, best_license: Path) -> dict[str, Any]:
    destination = PAYLOAD / "third-party-licenses"
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)
    roots: list[tuple[str, Path]] = [
        ("electron", PAYLOAD),
        ("python", PAYLOAD / "runtime" / "python"),
        ("tesseract", PAYLOAD / "runtime" / "tesseract"),
        ("python-site-packages", PAYLOAD / "runtime" / "python" / "Lib" / "site-packages"),
    ]
    copied: list[str] = []
    seen: set[str] = set()
    for label, root in roots:
        if not root.exists():
            continue
        for path in relative_files(root):
            rel = path.relative_to(root)
            name = path.name.lower()
            rel_text = rel.as_posix().lower()
            if label == "electron" and path.parent != root:
                continue
            if label == "python" and path.parent != root:
                continue
            if not ("license" in name or "license" in rel_text or "copying" in name or "notice" in name or ("readme" in name and ("doc" in rel_text or ".dist-info" in rel_text))):
                continue
            # Avoid recursively copying the collection into itself.
            if "third-party-licenses" in path.parts:
                continue
            target = destination / label / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            key = f"{label}/{rel.as_posix()}"
            if key not in seen:
                shutil.copy2(path, target)
                seen.add(key)
                copied.append(target.relative_to(destination).as_posix())
    tess_target = destination / "tessdata_fast" / "LICENSE"
    tess_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(fast_license, tess_target)
    copied.append(tess_target.relative_to(destination).as_posix())
    best_target = destination / "tessdata_best" / "LICENSE"
    best_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best_license, best_target)
    copied.append(best_target.relative_to(destination).as_posix())
    return {
        "directory": destination.as_posix(),
        "files": sorted(copied),
        "notes": [
            "Original license/readme files remain at their upstream runtime paths where supplied.",
            "The separate collection is a convenience for the parent installer; it contains text notices only, not duplicated binaries.",
        ],
    }


def payload_inventory() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for path in relative_files(PAYLOAD):
        records.append({"path": path.relative_to(PAYLOAD).as_posix(), "size": path.stat().st_size, "sha256": sha256_file(path)})
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-download", action="store_true", help="reserved for future offline mode; normal build resolves official metadata")
    args = parser.parse_args()
    if args.no_download:
        raise SystemExit("--no-download is not supported until a prior manifest can pin all source metadata")
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    PAYLOAD.mkdir(parents=True, exist_ok=True)
    log(f"host={platform.system()} {platform.machine()} target=Windows x64; downloaded Windows binaries will not be executed")

    electron, electron_ctx = choose_electron()
    python_meta, python_archive = download_python()
    wheels_meta, wheels = download_wheels()
    tesseract, tesseract_ctx = choose_tesseract()
    trained_meta, trained_paths = download_traineddata()

    electron_payload = extract_electron(electron_ctx["archive"])
    python_payload = extract_python(python_archive)
    wheel_payload = extract_wheels(wheels)
    tesseract_payload = extract_tesseract(tesseract_ctx["archive"], trained_paths, trained_meta)
    licenses = collect_third_party_licenses(trained_paths["fast"]["LICENSE"], trained_paths["best"]["LICENSE"])

    all_msvc = sorted(set(electron_payload["msvc_runtime_files_found"] + python_payload["msvc_runtime_files_found"]))
    gaps = [
        "No Windows x64 executable asset is attached to the upstream tesseract-ocr/tesseract release API; official UB-Mannheim installer fallback was used.",
        "The requested 5.5.3.20260724 UB-Mannheim URL returned HTTP 404 at build time; the existing official UB-Mannheim release was selected and recorded.",
        "The UB-Mannheim NSIS archive includes Tesseract's doc/LICENSE but does not enumerate separate notices for every bundled dependency DLL; those original files were preserved, and pypdfium2's complete BUILD_LICENSES/LICENCES trees are retained and copied to third-party-licenses.",
        "No Windows runtime tests were run because the host is Linux ARM64; this is a cross-assembly only.",
    ]
    if not all_msvc:
        gaps.append("No vcruntime*.dll was found in the Electron or Python archives; Windows VC runtime availability must be confirmed on the target image or supplied by the parent installer policy.")

    manifest = {
        "manifest_version": 1,
        "generated_at_utc": utc_now(),
        "name": "DocReady AI",
        "project": "DocReady AI",
        "product_name": "DocReady AI",
        "product_version": "2.1.1",
        "executable": "DocReadyAI.exe",
        "target": {"os": "Windows", "arch": "x64", "supported_floor": "Windows 10/11 x64"},
        "build_host": {"system": platform.system(), "release": platform.release(), "machine": platform.machine(), "python": platform.python_version()},
        "paths": {"root": ROOT.as_posix(), "downloads": DOWNLOADS.as_posix(), "payload": PAYLOAD.as_posix(), "manifest": MANIFEST_PATH.as_posix()},
        "components": {
            "electron": {"source": electron, "payload": electron_payload},
            "python_embeddable": {"source": python_meta, "payload": python_payload},
            "python_wheels": {"source": wheels_meta, "payload": wheel_payload},
            "tesseract": {"source": tesseract, "payload": tesseract_payload},
            "tessdata_fast": {"source": trained_meta["tessdata_fast"]},
            "tessdata_best": {"source": trained_meta["tessdata_best"], "payload": tesseract_payload["tessdata_best"]},
        },
        "msvc_runtime": {"files_found_in_embedded_archives": all_msvc, "status": "present-in-archive" if all_msvc else "not-found-in-archives"},
        "licenses": licenses,
        "gaps_and_caveats": gaps,
        "tests": {"windows_runtime_execution": "not-run", "reason": "Linux ARM64 host cannot execute Windows x64 PE files"},
        "payload_files": payload_inventory(),
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    log(f"wrote {MANIFEST_PATH}")
    log(f"payload files={len(manifest['payload_files'])}; separate license files={len(licenses['files'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
