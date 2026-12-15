#!/bin/sh
# Install or upgrade kitty-kater:
#
#     curl -fsSL https://kater.sh/kitty/install.sh | sh
#
# Run it again to upgrade. It never edits kitty.conf or .env: it prints what is left to set up.
#
# Optional settings:
#   KTM_INSTALL_DIR      where the code goes (default ~/.kitty-kater)
#   KTM_INSTALL_VERSION  a release tag such as v0.7.0, or main (default: the newest release)
#   KTM_INSTALL_BIN      where the kitty-kater command goes (default ~/.local/bin)
#   KTM_INSTALL_REPO     the git repository to install from
set -eu

REPO=${KTM_INSTALL_REPO:-https://github.com/guohai/kitty-kater.git}
DIR=${KTM_INSTALL_DIR:-$HOME/.kitty-kater}
BIN=${KTM_INSTALL_BIN:-$HOME/.local/bin}
FIRST_RELEASE="0 7 0"   # the first release this installer can install

say() { printf '%s\n' "$*"; }
fail() {
    if [ -n "${PARTIAL:-}" ]; then rm -rf "$PARTIAL"; fi
    printf 'kitty-kater install: %s\n' "$*" >&2
    exit 1
}
shown() { case $1 in "$HOME"/*) printf '~%s' "${1#"$HOME"}" ;; *) printf '%s' "$1" ;; esac; }

# Apple's git and python3 in /usr/bin are stubs that open an installer dialog until the
# command line tools are present, so check for those first instead of running them.
need() {
    found=$(command -v "$1" 2>/dev/null) || fail "$1 is required. $2"
    if [ "$(uname -s)" = Darwin ] && [ "$found" = "/usr/bin/$1" ] && ! xcode-select -p >/dev/null 2>&1; then
        fail "$1 needs Apple's command line tools. Run: xcode-select --install"
    fi
}

check_tools() {
    case $(uname -s) in
        Darwin | Linux) ;;
        *) fail "kitty-kater runs on macOS and Linux." ;;
    esac
    need git "Install git, then run this again."
    need python3 "Install Python 3.8 or newer, then run this again."
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' </dev/null ||
        fail "Python 3.8 or newer is required; python3 is $(python3 -V 2>&1)."
}

# The newest release tag, or main when no release has this installer yet.
pick_version() {
    if [ -n "${KTM_INSTALL_VERSION:-}" ]; then
        printf '%s' "$KTM_INSTALL_VERSION"
        return
    fi
    tags=$(git ls-remote --tags --refs "$REPO" 'v*' </dev/null) || fail "cannot reach $REPO"
    printf '%s\n' "$tags" | python3 -c '
import re, sys
first = tuple(int(n) for n in sys.argv[1].split())
best = None
for line in sys.stdin:
    tag = line.rsplit("refs/tags/", 1)[-1].strip()
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    if match and tuple(map(int, match.groups())) >= first:
        version = tuple(map(int, match.groups()))
        best = max(best or (version, tag), (version, tag))
print(best[1] if best else "main", end="")
' "$FIRST_RELEASE"
}

target_of() {
    if git -C "$DIR" rev-parse -q --verify "refs/tags/$1^{commit}" >/dev/null 2>&1; then
        printf 'refs/tags/%s' "$1"
    elif git -C "$DIR" rev-parse -q --verify "refs/remotes/origin/$1^{commit}" >/dev/null 2>&1; then
        printf 'refs/remotes/origin/%s' "$1"
    else
        fail "no version or branch named $1 in $REPO"
    fi
}

fetch() {
    git -C "$DIR" fetch --quiet --force --tags origin \
        "+refs/heads/*:refs/remotes/origin/*" </dev/null || fail "cannot fetch from $REPO"
}

# Local edits to tracked files, such as config.json, ride along through the upgrade.
switch_to() {
    stashed=
    if ! git -C "$DIR" diff --quiet HEAD --; then
        git -C "$DIR" -c user.name=kitty-kater -c user.email=kitty-kater@localhost \
            stash push --quiet -m "kitty-kater upgrade: your local changes" </dev/null
        stashed=1
    fi
    git -C "$DIR" checkout --quiet --detach "$1" </dev/null
    if [ -n "$stashed" ] && ! git -C "$DIR" stash pop --quiet </dev/null 2>/dev/null; then
        git -C "$DIR" reset --quiet --hard </dev/null
        say "Your changes to these files conflict with the new version, so they were set aside:"
        git -C "$DIR" stash show --name-only 'stash@{0}' </dev/null | sed 's/^/    /'
        say "See them with: git -C $(shown "$DIR") stash show -p"
    fi
}

install_code() {
    if [ -d "$DIR/.git" ]; then
        if branch=$(git -C "$DIR" symbolic-ref -q --short HEAD 2>/dev/null); then
            fail "$(shown "$DIR") is a git checkout on branch $branch, not one this installer made. Update it with git pull."
        fi
        if [ ! -d "$DIR/kitty_kater" ] && [ ! -d "$DIR/kitty_tab_monitor" ]; then
            fail "$(shown "$DIR") is a git checkout of something else. Move it away or set KTM_INSTALL_DIR."
        fi
        git -C "$DIR" remote set-url origin "$REPO"
        fetch
        before=$(git -C "$DIR" rev-parse HEAD)
        target=$(target_of "$VERSION")
        if [ "$(git -C "$DIR" rev-parse "$target^{commit}")" = "$before" ]; then
            say "kitty-kater is already up to date in $(shown "$DIR")."
        else
            switch_to "$target"
            UPGRADED=1
            say "Upgraded kitty-kater in $(shown "$DIR")."
        fi
    elif [ -e "$DIR" ]; then
        fail "$(shown "$DIR") exists but is not a kitty-kater checkout. Move it away or set KTM_INSTALL_DIR."
    else
        # Build the checkout beside its final place, so a failed install leaves nothing behind.
        final=$DIR
        DIR=$final.installing.$$
        PARTIAL=$DIR
        mkdir -p "$(dirname "$final")"
        git clone --quiet --no-checkout "$REPO" "$DIR" </dev/null || fail "cannot clone $REPO"
        fetch
        target=$(target_of "$VERSION")
        git -C "$DIR" checkout --quiet --detach "$target" </dev/null
        mv "$DIR" "$final"
        DIR=$final
        PARTIAL=
        say "Installed kitty-kater in $(shown "$DIR")."
    fi
}

# Data from before the rename moves to the new name once.
move_old_data() {
    old=$HOME/.local/share/kitty-tab-monitor
    new=$HOME/.local/share/kitty-kater
    if [ -d "$old" ] && [ ! -e "$new" ]; then
        mv "$old" "$new"
        say "Moved your data from $(shown "$old") to $(shown "$new")."
    fi
}

install_command() {
    command=$BIN/kitty-kater
    marker="# Written by the kitty-kater installer."
    if [ -e "$command" ] && ! grep -qF "$marker" "$command" 2>/dev/null; then
        say "Left $(shown "$command") alone: it was not written by this installer."
        say "Run kitty-kater as $(shown "$DIR")/run.sh instead."
        command=$DIR/run.sh
        return
    fi
    mkdir -p "$BIN"
    quoted=$(printf '%s' "$DIR/run.sh" | sed "s/'/'\\\\''/g")
    printf '#!/bin/sh\n%s\nexec '\''%s'\'' "$@"\n' "$marker" "$quoted" >"$command.tmp"
    chmod 755 "$command.tmp"
    mv "$command.tmp" "$command"
}

main() {
    check_tools
    VERSION=$(pick_version)
    UPGRADED=
    install_code
    move_old_data
    install_command
    source=$VERSION
    if [ "$VERSION" = main ]; then
        source="main ($(git -C "$DIR" rev-parse --short HEAD))"
    fi
    say ""
    (cd "$DIR" && python3 -m kitty_kater.setup_check --source "$source" --command "$command" \
        ${UPGRADED:+--upgraded}) </dev/null
}

main "$@"
