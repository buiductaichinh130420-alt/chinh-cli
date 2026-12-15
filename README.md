# Chinh Code CLI (`chinh`)

Cross-platform terminal AI coding & reverse-engineering agent (macOS & Windows).

## Install

### macOS / Linux
```bash
curl -fsSL https://raw.githubusercontent.com/buiductaichinh130420-alt/chinh-cli/main/install.sh | bash
```

### Windows (PowerShell)
```powershell
git clone https://github.com/buiductaichinh130420-alt/chinh-cli.git "$env:USERPROFILE\chinh-cli"
cd "$env:USERPROFILE\chinh-cli"
.\install.ps1
```

## Run & Update
- Start: `chinh` (first run prompts for `Base URL`, `API Key`, `Model`)
- Resume last session: `chinh -c`
- Update to latest GitHub version: type `/update` inside `chinh` or run `chinh --update`
