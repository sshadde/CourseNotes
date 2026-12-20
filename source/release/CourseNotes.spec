from pathlib import Path

from PyInstaller.utils.hooks import copy_metadata

root = Path(SPECPATH).parent
client_icon = root / "notes_app" / "resources" / "course-notes.ico"

client = Analysis(
    [str(root / "release" / "client_entry.py")],
    pathex=[str(root)],
    datas=[
        (str(root / "docs" / "design" / "client-v1.sql"), "docs/design"),
        (str(root / "notes_app" / "resources" / "tag-model-v1.json"), "notes_app/resources"),
        (str(client_icon), "notes_app/resources"),
        *copy_metadata("keyring"),
    ],
    hiddenimports=["keyring.backends.Windows", "win32ctypes.pywin32.win32cred"],
    excludes=["pytest", "matplotlib", "IPython", "tkinter", "pandas", "numba"],
)
client_exe = EXE(
    PYZ(client.pure), client.scripts, [], exclude_binaries=True,
    name="CourseNotes", console=False, upx=False, icon=str(client_icon),
)
client_bundle = COLLECT(
    client_exe, client.binaries, client.datas, name="CourseNotes", upx=False,
)

server = Analysis(
    [str(root / "release" / "server_entry.py")],
    pathex=[str(root)],
    datas=[
        (str(root / "docs" / "design" / "server-v1.sql"), "docs/design"),
        *copy_metadata("keyring"),
    ],
    hiddenimports=["keyring.backends.Windows", "win32ctypes.pywin32.win32cred",
                   "uvicorn.logging", "uvicorn.loops.asyncio",
                   "uvicorn.protocols.http.h11_impl", "uvicorn.lifespan.on"],
    excludes=["PySide6", "numpy", "scipy", "sklearn", "pytest", "tkinter"],
)
server_exe = EXE(
    PYZ(server.pure), server.scripts, [], exclude_binaries=True,
    name="CourseNotesServer", console=True, upx=False,
)
server_bundle = COLLECT(
    server_exe, server.binaries, server.datas, name="CourseNotesServer", upx=False,
)
