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
import zipfile
from pathlib import Path

REQUIRED_PACKAGES = ("stackemic-core", "stackemic-lsp")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _target() -> dict[str, str]:
    system = {"darwin": "darwin", "linux": "linux", "windows": "win32"}.get(
        platform.system().lower()
    )
    architecture = {
        "aarch64": "arm64",
        "amd64": "x64",
        "arm64": "arm64",
        "x86_64": "x64",
    }.get(platform.machine().lower())
    if system is None or architecture is None:
        raise ValueError(f"Unsupported VSIX target: {platform.system()} / {platform.machine()}")
    return {
        "architecture": architecture,
        "os": system,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
    }


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def _lsp_message(payload: dict[str, object]) -> bytes:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


def _start_lsp(
    command: list[str],
    project_root: Path,
    *,
    timeout_seconds: int = 30,
    env: dict[str, str] | None = None,
) -> None:
    request = b"".join(
        (
            _lsp_message(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "capabilities": {},
                        "processId": None,
                        "rootUri": project_root.as_uri(),
                    },
                }
            ),
            _lsp_message({"jsonrpc": "2.0", "method": "initialized", "params": {}}),
            _lsp_message({"jsonrpc": "2.0", "id": 2, "method": "shutdown", "params": None}),
            _lsp_message({"jsonrpc": "2.0", "method": "exit", "params": None}),
        )
    )
    process = subprocess.run(
        command,
        input=request,
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
        env=env,
    )
    if process.returncode != 0 or re.search(rb'"id"\s*:\s*1', process.stdout) is None:
        raise RuntimeError(
            "Bundled LSP startup failed.\n"
            + process.stdout.decode("utf-8", errors="replace")
            + process.stderr.decode("utf-8", errors="replace")
        )


def verify_vsix(vsix: Path, output_dir: Path) -> dict[str, object]:
    target = _target()
    with tempfile.TemporaryDirectory(prefix="stackemic-vsix-") as raw_temp:
        temp = Path(raw_temp)
        with zipfile.ZipFile(vsix) as archive:
            for member in archive.infolist():
                destination = (temp / member.filename).resolve()
                if temp.resolve() not in destination.parents and destination != temp.resolve():
                    raise ValueError(f"VSIX contains unsafe path '{member.filename}'.")
            archive.extractall(temp)
        extension = temp / "extension"
        package = json.loads((extension / "package.json").read_text(encoding="utf-8"))
        version = str(package["version"])
        wheelhouse = extension / "server" / "wheelhouse"
        manifest = json.loads((wheelhouse / "wheelhouse-manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format_version") != 1 or manifest.get("extension_version") != version:
            raise ValueError("VSIX wheelhouse manifest has the wrong format or release version.")
        if manifest.get("target") != target:
            raise ValueError(f"VSIX target {manifest.get('target')} does not match {target}.")
        declared = {entry["filename"]: entry for entry in manifest.get("wheels", [])}
        actual = {path.name: path for path in wheelhouse.glob("*.whl")}
        if set(declared) != set(actual):
            raise ValueError("VSIX wheelhouse contents do not match its manifest.")
        for filename, entry in declared.items():
            wheel = actual[filename]
            if wheel.stat().st_size != entry["size"] or _sha256(wheel) != entry["sha256"]:
                raise ValueError(f"VSIX wheel '{filename}' failed hash verification.")
        packages = manifest.get("packages", {})
        if any(packages.get(name) != version for name in REQUIRED_PACKAGES):
            raise ValueError("VSIX internal package versions do not match the extension version.")
        if "pip" not in packages:
            raise ValueError(
                "VSIX wheelhouse does not bundle the pip wheel the launcher installs with."
            )

        venv = temp / "clean-install"
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        python = _venv_python(venv)
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-index",
                "--find-links",
                str(wheelhouse),
                *[f"{name}=={version}" for name in REQUIRED_PACKAGES],
            ],
            check=True,
        )
        installed = json.loads(
            subprocess.run(
                [
                    str(python),
                    "-c",
                    (
                        "import importlib.metadata,json; "
                        "print(json.dumps({name: importlib.metadata.version(name) "
                        f"for name in {REQUIRED_PACKAGES!r}}}))"
                    ),
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        )
        if any(installed.get(name) != version for name in REQUIRED_PACKAGES):
            raise ValueError("Clean VSIX install resolved mismatched internal package versions.")
        launcher = extension / "dist" / "serverLauncher.js"
        if not launcher.is_file():
            raise ValueError("VSIX does not contain dist/serverLauncher.js.")
        node = shutil.which("node")
        if node is None:
            raise RuntimeError("Node.js is required to verify the bundled VSIX launcher.")
        storage = temp / "launcher-storage"
        launcher_command = [
            node,
            str(launcher),
            "--extension-dir",
            str(extension),
            "--storage-dir",
            str(storage),
            "--bootstrap-python",
            sys.executable,
            "--",
            "--stdio",
            "--project-root",
            str(temp),
        ]
        _start_lsp(launcher_command, temp, timeout_seconds=180)
        _start_lsp(launcher_command, temp)

        # Hosts such as Debian without python3-venv have no ensurepip. The launcher
        # must prepare and start the server there from the bundled pip wheel.
        no_ensurepip = temp / "no-ensurepip"
        no_ensurepip.mkdir()
        (no_ensurepip / "ensurepip.py").write_text(
            "raise ModuleNotFoundError(\"No module named 'ensurepip'\")\n",
            encoding="utf-8",
        )
        isolated_env = {**os.environ, "PYTHONPATH": str(no_ensurepip)}
        isolated_options = [
            node,
            str(launcher),
            "--extension-dir",
            str(extension),
            "--storage-dir",
            str(temp / "launcher-storage-no-ensurepip"),
            "--bootstrap-python",
            sys.executable,
        ]
        prepared = subprocess.run(
            [*isolated_options, "--prepare"],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            env=isolated_env,
        )
        if prepared.returncode != 0:
            raise RuntimeError(f"Launcher prepare without ensurepip failed.\n{prepared.stderr}")
        if not Path(json.loads(prepared.stdout)["python"]).is_file():
            raise RuntimeError(f"Launcher prepare reported no server Python: {prepared.stdout}")
        isolated_command = [*isolated_options, "--", "--stdio", "--project-root", str(temp)]
        _start_lsp(isolated_command, temp, env=isolated_env)

    output_dir.mkdir(parents=True, exist_ok=True)
    qualified = output_dir / (
        f"stackemic-vscode-{version}-{target['os']}-{target['architecture']}-py{target['python']}.vsix"
    )
    shutil.copy2(vsix, qualified)
    digest = _sha256(qualified)
    digest_path = Path(f"{qualified}.sha256")
    digest_path.write_text(f"{digest}  {qualified.name}\n", encoding="utf-8")
    summary = {
        "format_version": 1,
        "launcher_reused_environment": True,
        "launcher_started": True,
        "launcher_without_ensurepip": True,
        "lsp_started": True,
        "packages": {name: version for name in REQUIRED_PACKAGES},
        "sha256": digest,
        "target": target,
        "version": version,
        "vsix": str(qualified),
    }
    (output_dir / f"{qualified.name}.json").write_text(
        json.dumps(summary, allow_nan=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(summary, allow_nan=False, sort_keys=True))
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean-install and verify a target VSIX.")
    parser.add_argument("--vsix", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    verify_vsix(args.vsix.resolve(), args.output_dir.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
