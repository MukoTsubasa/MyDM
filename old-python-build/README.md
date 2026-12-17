# Old Python build (MyDM 1.0.2 Beta)

The original Python implementation of MyDM, kept for reference, parity
comparison and history. The current product is the native C++/Win32 build in
`../native/`. This folder is not the shipping build.

See [`PYTHON_README.md`](PYTHON_README.md) for the original Python documentation.

## Layout

| Path | Contents |
|---|---|
| `app/`, `core/`, `native_host/` | Python application, download engine and messaging host |
| `run.py`, `cli.py` | GUI and headless entry points |
| `*.spec` | PyInstaller specifications for the app, host, installer, uninstaller and updater |
| `tools/` | Packaging, installer, updater and release tools |
| `installer/` | PowerShell installer/host-registration scripts |
| `tests/` | Python-only tests (the native suite stays in `../tests/`) |

## Running

`app` and `core` are top-level packages, so this directory must be on
`sys.path`:

```powershell
cd old-python-build
python run.py            # GUI
python cli.py list       # headless CLI
python -m unittest discover -s tests -v
```

The virtual environment must have the dependencies from `PYTHON_README.md`
(Pillow, tkinterdnd2).

## Notes

- The Python build's installer and `dist\` output are archived outside the
  repository (they are binaries, not source).
- The native tests in `../tests/` import `core`/`app` from here for parity
  checks; `../tests/__init__.py` adds this folder to `sys.path`.
