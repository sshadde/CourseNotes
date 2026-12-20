"""Запуск Windows-сборки из отдельного рабочего каталога."""

import argparse
import json
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from notes_app.tag_model import DEFAULT_MODEL

from .stand import process_environment


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--distribution", type=Path, default=Path("dist/windows-x64"))
    parser.add_argument("--output", type=Path, default=Path("build/test-results/frozen"))
    parser.add_argument("--qt-scale-factor", type=float)
    args = parser.parse_args()
    env = process_environment()
    if args.qt_scale_factor is not None:
        if not 0.5 <= args.qt_scale_factor <= 3:
            parser.error("Коэффициент Qt должен быть от 0,5 до 3.")
        env["QT_SCALE_FACTOR"] = str(args.qt_scale_factor)
    output = args.output.absolute()
    output.mkdir(exist_ok=True, parents=True)
    report = output / "installation.json"
    if report.exists():
        parser.error(
            "Укажите другой каталог проверки, чтобы сохранить предыдущий результат."
        )
    with TemporaryDirectory(prefix="CourseNotes-install-") as directory:
        root = Path(directory)
        copied = root / "Чистая установка"
        run_from = root / "Пустая рабочая папка"
        run_from.mkdir()
        shutil.copytree(args.distribution / "CourseNotes", copied)
        shutil.copytree(
            args.distribution / "CourseNotesServer", root / "CourseNotesServer"
        )
        application = copied / "CourseNotes.exe"
        launched = subprocess.run(
            [str(application), "--verify-installation", str(report)],
            cwd=run_from,
            env=env,
            timeout=120,
        )
        if not report.is_file():
            raise RuntimeError(
                f"Сборка не записала протокол, код выхода {launched.returncode}."
            )
        result = json.loads(report.read_text(encoding="utf-8"))
        if launched.returncode or not result.get("ok"):
            raise RuntimeError(f"Проверка сборки не пройдена: {result}")
        assert result["python_frozen"] and result["network_calls"] == 0
        assert result["model_sha256"] == sha256(DEFAULT_MODEL.read_bytes()).hexdigest()
        assert result["profile_picker"]["note_received_over_https"]

        profile = root / "Профиль обычного запуска"
        with subprocess.Popen(
            [str(application), "--profile", str(profile)],
            cwd=run_from,
            env=env,
        ) as process:
            try:
                deadline = monotonic() + 15
                while (
                    not (profile / "profile.lock").is_file() and monotonic() < deadline
                ):
                    if process.poll() is not None:
                        break
                    sleep(0.1)
                assert (profile / "profile.lock").is_file() and process.poll() is None
            finally:
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=10)
        result["normal_entry_point_started"] = True
        result["separate_working_directory"] = True
        result["bundle_copied_outside_project"] = True
        report.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(f"Проверено: {report}")


if __name__ == "__main__":
    main()
