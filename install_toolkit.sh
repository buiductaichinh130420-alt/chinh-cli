#!/usr/bin/env bash
set -euo pipefail

echo "[1/2] Installing Python RE & Web analysis packages via pip3..."
pip3 install --user --upgrade capstone pefile pyelftools frida-tools sqlmap requests playwright
python3 -m playwright install chromium || true

if command -v brew >/dev/null 2>&1; then
  echo "[2/2] Installing CLI & binary analysis tools via Homebrew..."
  brew install nmap radare2 binwalk ffuf nuclei
  brew install --cask ghidra || true
else
  echo "[2/2] Homebrew not found. Install Homebrew first, then run:"
  echo '  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
  echo "  brew install nmap radare2 binwalk ffuf nuclei && brew install --cask ghidra"
fi

echo "Done."
