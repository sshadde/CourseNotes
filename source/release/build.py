"""Воспроизводимая сборка и архивирование поставки Windows x64."""

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
from hashlib import file_digest
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]
BUNDLES = ("CourseNotes", "CourseNotesServer")


def licensed_dependencies(output: Path) -> dict[str, str]:
    direct = [
        Requirement(row)
        for row in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
        if row and not row.startswith("#")
    ]
    pending = direct.copy()
    versions = {}
    while pending:
        requirement = pending.pop()
        if requirement.marker and not requirement.marker.evaluate():
            continue
        package = distribution(requirement.name)
        name = package.metadata["Name"]
        if name in versions:
            continue
        versions[name] = package.version
        pending.extend(Requirement(row) for row in package.requires or [])
        target = output / f"{name}-{package.version}"
        for index, file in enumerate(package.files or []):
            if ".dist-info" in str(file) and (
                "licenses" in file.parts
                or file.name.upper().startswith(("LICENSE", "NOTICE", "COPYING"))
            ):
                target.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(
                    package.locate_file(file), target / f"{index:04d}-{file.name}"
                )
    return dict(sorted(versions.items()))


def archive(output: Path) -> Path:
    directories = [output / name for name in BUNDLES]
    for folder in directories:
        if not (folder / f"{folder.name}.exe").is_file():
            raise FileNotFoundError(f"Отсутствует исполняемый файл {folder.name}.")
    version_file = output / "BUILD-INFO.json"
    license_dir = output / "third-party"
    versions = licensed_dependencies(license_dir)
    qt_notice = license_dir / "Qt-6.12.1"
    qt_notice.mkdir(exist_ok=True, parents=True)
    for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):
        shutil.copyfile(ROOT / "release" / "licenses" / name, qt_notice / name)
    cpython_license = Path(sys.base_prefix) / "LICENSE.txt"
    if cpython_license.is_file():
        shutil.copyfile(cpython_license, license_dir / "CPython-LICENSE.txt")
    version_file.write_text(
        json.dumps(
            {
                "build_python": platform.python_version(),
                "target": "Windows x64",
                "packager": distribution("pyinstaller").version,
                "dependency_versions": versions,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    readme = output / "START.md"
    shutil.copyfile(ROOT / "release" / readme.name, readme)
    archive_path = output / "CourseNotes-Windows-x64.zip"
    members = [readme, version_file]
    for directory in (*directories, license_dir):
        members.extend(path for path in directory.rglob("*") if path.is_file())
    with ZipFile(archive_path, "x", ZIP_DEFLATED, compresslevel=5) as bundle:
        for path in sorted(members):
            bundle.write(path, path.relative_to(output).as_posix())
    with archive_path.open("rb") as stream:
        checksum = file_digest(stream, "sha256").hexdigest()
    archive_path.with_suffix(".zip.sha256").write_text(
        f"{checksum}  {archive_path.name}\n", encoding="ascii"
    )
    return archive_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "windows-x64")
    parser.add_argument("--archive-existing", action="store_true")
    args = parser.parse_args()
    output = args.output.absolute()
    if sys.platform != "win32" or platform.machine().lower() not in {"amd64", "x86_64"}:
        parser.error("Сборку нужно выполнять на Windows x64.")
    if not args.archive_existing:
        if output.exists():
            parser.error("Выходной каталог уже существует. Укажите свободный каталог.")
        output.mkdir(parents=True)
        subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "PyInstaller",
                "--distpath",
                str(output),
                "--workpath",
                str(ROOT / "build" / output.name),
                "--log-level",
                "WARN",
                str(ROOT / "release" / "CourseNotes.spec"),
            ],
            cwd=ROOT,
            check=True,
            env=os.environ | {"PYTHONUTF8": "1"},
        )
    elif (output / "CourseNotes-Windows-x64.zip").exists():
        parser.error("Архив уже существует. Выберите другой выходной каталог.")
    print(archive(output))


if __name__ == "__main__":
    main()
