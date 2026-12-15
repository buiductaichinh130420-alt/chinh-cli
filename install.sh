#!/usr/bin/env bash
set -euo pipefail

DIR="${HOME}/.chinh-cli"
REPO="https://github.com/buiductaichinh130420-alt/chinh-cli.git"

if [ -d "$DIR/.git" ]; then
  git -C "$DIR" pull origin main
else
  git clone "$REPO" "$DIR"
fi

mkdir -p "${HOME}/.local/bin"
cat > "${HOME}/.local/bin/chinh" <<EOF
#!/usr/bin/env bash
exec python3 "$DIR/opencode.py" "\$@"
EOF
chmod +x "${HOME}/.local/bin/chinh"

for rc in "${HOME}/.zshrc" "${HOME}/.bashrc"; do
  [ -f "$rc" ] && (grep -q '.local/bin' "$rc" || echo 'export PATH="$HOME/.local/bin:$PATH"' >> "$rc")
done

echo "Installed! Open a new terminal and run: chinh"
