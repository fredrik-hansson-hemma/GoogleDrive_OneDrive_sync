#!/usr/bin/env bash
# Interactive helper: installs rclone and guides you through configuring
# one Google Drive remote and up to three OneDrive remotes.

set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
info()    { echo -e "${GREEN}[INFO]${NC} $*"; }
warning() { echo -e "${YELLOW}[WARN]${NC} $*"; }
step()    { echo -e "\n${GREEN}=== $* ===${NC}"; }

# ── 1. Install rclone if missing ──────────────────────────────────────────────
step "Install rclone"
if command -v rclone &>/dev/null; then
    info "rclone is already installed: $(rclone --version | head -1)"
else
    info "Installing rclone..."
    curl -fsSL https://rclone.org/install.sh | sudo bash
    info "rclone installed: $(rclone --version | head -1)"
fi

# ── 2. Configure Google Drive ─────────────────────────────────────────────────
step "Configure Google Drive"
if rclone listremotes | grep -q "^gdrive:"; then
    info "Remote 'gdrive' already exists — skipping."
else
    info "Starting rclone config for Google Drive..."
    echo ""
    echo "In the interactive menu:"
    echo "  → n   (new remote)"
    echo "  → name: gdrive"
    echo "  → Choose 'Google Drive' (type the number shown)"
    echo "  → Press Enter to skip client_id and client_secret"
    echo "  → Scope: 1 (full access)"
    echo "  → Follow the browser OAuth flow"
    echo ""
    read -rp "Press Enter to open rclone config..."
    rclone config
fi

# ── 3. Configure OneDrive accounts ───────────────────────────────────────────
step "Configure OneDrive accounts"
echo ""
echo "You said you have up to 3 OneDrive accounts."
read -rp "How many OneDrive accounts do you want to configure? (1-3): " COUNT

for i in $(seq 1 "$COUNT"); do
    REMOTE_NAME="onedrive${i}"
    if rclone listremotes | grep -q "^${REMOTE_NAME}:"; then
        info "Remote '${REMOTE_NAME}' already exists — skipping."
    else
        info "Configuring OneDrive account #${i} as '${REMOTE_NAME}'..."
        echo ""
        echo "In the interactive menu:"
        echo "  → n   (new remote)"
        echo "  → name: ${REMOTE_NAME}"
        echo "  → Choose 'Microsoft OneDrive' (type the number shown)"
        echo "  → Press Enter to skip client_id and client_secret"
        echo "  → Follow the browser OAuth flow"
        echo "  → Choose your OneDrive type (personal / business)"
        echo ""
        read -rp "Press Enter to open rclone config for account #${i}..."
        rclone config
    fi
done

# ── 4. Verify all remotes ─────────────────────────────────────────────────────
step "Verify configured remotes"
echo ""
REMOTES=$(rclone listremotes)
echo "Your remotes:"
echo "$REMOTES"
echo ""

for remote in $REMOTES; do
    info "Testing access to ${remote} ..."
    if rclone lsd "$remote" --max-depth 1 &>/dev/null; then
        echo -e "  ${GREEN}OK${NC} — can list ${remote}"
    else
        echo -e "  ${RED}FAIL${NC} — cannot access ${remote}"
    fi
done

# ── 5. Print next steps ───────────────────────────────────────────────────────
step "Ready to migrate"
echo ""
echo "Run a dry-run first to see what would be copied:"
echo ""

ONEDRIVE_ARGS=""
FIRST_ONEDRIVE=""
for remote in $REMOTES; do
    if [[ "$remote" == onedrive* ]]; then
        if [[ -z "$FIRST_ONEDRIVE" ]]; then
            FIRST_ONEDRIVE="$remote"
            ONEDRIVE_ARGS="--onedrive $remote"
        else
            ONEDRIVE_ARGS="$ONEDRIVE_ARGS --check-also $remote"
        fi
    fi
done

echo "  python3 migrate.py \\"
echo "    --gdrive gdrive: \\"
echo "    $ONEDRIVE_ARGS \\"
echo "    --checksums \\"
echo "    --dry-run"
echo ""
echo "When satisfied, remove --dry-run to actually copy."
echo "Add --delete-after to remove files from Google Drive after copying."
