# Compatibility entrypoints

This directory keeps the command names from the former offline CPU bundle.
It no longer contains or expects bundled Python installers, wheels, FFmpeg, or
model files.

- `setup_cpu.ps1` forwards to the current root deployment in CPU mode.
- `start_cpu.ps1` forwards to the current root start script.
- `verify_cpu_install.py` re-runs verification from `.runtime/deployment.json`.

New installations should use `deploy.cmd` and `start.cmd` from the repository
root.

