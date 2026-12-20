#!/bin/bash
# Signing helpers for .github/workflows/release-macos-app.yml (macOS, bash 3.2).
# Secrets arrive only through environment variables of the step that needs them.
set -euo pipefail

BUNDLE_ID=org.orion2re.game
tools_dir=$(cd "$(dirname "$0")" && pwd)
# Every temporary file, including key material, lives here and is removed on exit.
work_root=$(mktemp -d)
trap 'rm -rf "$work_root"' EXIT

die() { echo "error: $*" >&2; exit 1; }

# require-env NAME...: fail early, naming every missing variable.
cmd_require_env() {
    local missing="" name
    for name in "$@"; do
        [ -n "${!name:-}" ] || missing="$missing $name"
    done
    [ -z "$missing" ] || die "missing required secrets:$missing"
}

# verify-contents APP: the pre-signing verifier ignores nothing, so check a copy without the signature folder.
cmd_verify_contents() {
    local app=$1 scratch mods="" mod
    scratch=$(mktemp -d "$work_root/XXXXXX")
    ditto "$app" "$scratch/app"
    # The signature folder and the stapled ticket are added after the build.
    rm -rf "$scratch/app/Contents/_CodeSignature" "$scratch/app/Contents/CodeResources"
    for mod in "$scratch"/app/Contents/Resources/data/mods/*.zip; do
        [ -e "$mod" ] || continue
        mods="$mods --mod $(basename "$mod" .zip)"
    done
    # shellcheck disable=SC2086
    python3 -I "$tools_dir/verify_standalone_app.py" "$scratch/app" $mods
    if [ -n "$(find "$app" -iname '*.lbx')" ]; then
        die "an original game file (*.LBX) is inside the app"
    fi
}

# min-os APP: the minimum macOS version recorded in the executable.
cmd_min_os() {
    local info
    info=$(otool -l "$1/Contents/MacOS/orion2re")
    printf '%s\n' "$info" | awk '$1 == "minos" { print $2; exit }'
}

# keychain: needs KEYCHAIN_PATH, MACOS_CERT_P12_BASE64, MACOS_CERT_PASSWORD, APPLE_TEAM_ID.
cmd_keychain() {
    cmd_require_env KEYCHAIN_PATH MACOS_CERT_P12_BASE64 MACOS_CERT_PASSWORD APPLE_TEAM_ID
    local password p12 identities hash name existing line
    password=$(openssl rand -hex 24)
    p12="$work_root/cert.p12"
    ( umask 077; printf '%s' "$MACOS_CERT_P12_BASE64" | base64 --decode > "$p12" )
    # Keep the runner's keychain search list so cleanup can restore it exactly.
    security list-keychains -d user | sed -e 's/^[[:space:]]*"//' -e 's/"$//' > "$RUNNER_TEMP/keychains.orig"
    security create-keychain -p "$password" "$KEYCHAIN_PATH"
    security set-keychain-settings -lut 3600 "$KEYCHAIN_PATH"
    security unlock-keychain -p "$password" "$KEYCHAIN_PATH"
    security import "$p12" -P "$MACOS_CERT_PASSWORD" -f pkcs12 -k "$KEYCHAIN_PATH" -T /usr/bin/codesign
    security set-key-partition-list -S apple-tool:,apple: -s -k "$password" "$KEYCHAIN_PATH" >/dev/null
    # Make the keychain visible to codesign (certificate chain lookup) ahead of the others.
    existing=()
    while IFS= read -r line; do [ -z "$line" ] || existing+=("$line"); done < "$RUNNER_TEMP/keychains.orig"
    security list-keychains -d user -s "$KEYCHAIN_PATH" ${existing[@]+"${existing[@]}"}
    # A p12 may hold several identities: keep the Developer ID Application ones of this team.
    identities=$(security find-identity -v -p codesigning "$KEYCHAIN_PATH" |
        grep "Developer ID Application:.*($APPLE_TEAM_ID)\"" || true)
    [ "$(printf '%s\n' "$identities" | grep -c .)" = 1 ] ||
        die "expected exactly one valid Developer ID Application identity for team $APPLE_TEAM_ID in the certificate"
    hash=$(printf '%s' "$identities" | awk '{ print $2 }')
    name=$(printf '%s' "$identities" | sed 's/^[^"]*"\(.*\)".*$/\1/')
    case $name in
        *"($APPLE_TEAM_ID)") ;;
        *) die "the certificate's team does not match APPLE_TEAM_ID" ;;
    esac
    echo "Using identity: $name"
    echo "CODESIGN_IDENTITY=$hash" >> "$GITHUB_ENV"
}

# sign APP: needs KEYCHAIN_PATH and CODESIGN_IDENTITY.
cmd_sign() {
    cmd_require_env KEYCHAIN_PATH CODESIGN_IDENTITY
    codesign --force --options runtime --timestamp --identifier "$BUNDLE_ID" \
        --keychain "$KEYCHAIN_PATH" --sign "$CODESIGN_IDENTITY" "$1"
    codesign --verify --strict --deep --verbose=2 "$1"
}

# notarize APP: needs NOTARY_KEY_P8_BASE64, NOTARY_KEY_ID, NOTARY_ISSUER_ID. Staples on success.
cmd_notarize() {
    cmd_require_env NOTARY_KEY_P8_BASE64 NOTARY_KEY_ID NOTARY_ISSUER_ID
    local app=$1 scratch id status
    scratch=$(mktemp -d "$work_root/XXXXXX")
    ( umask 077; printf '%s' "$NOTARY_KEY_P8_BASE64" | base64 --decode > "$scratch/key.p8" )
    ditto -c -k --keepParent --norsrc --noextattr --noqtn --noacl "$app" "$scratch/submit.zip"
    xcrun notarytool submit "$scratch/submit.zip" --key "$scratch/key.p8" \
        --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER_ID" \
        --wait --output-format json > "$scratch/result.json" || true
    cat "$scratch/result.json"
    status=$(plutil -extract status raw -o - "$scratch/result.json" 2>/dev/null || true)
    id=$(plutil -extract id raw -o - "$scratch/result.json" 2>/dev/null || true)
    if [ "$status" != Accepted ]; then
        [ -z "$id" ] || xcrun notarytool log "$id" --key "$scratch/key.p8" \
            --key-id "$NOTARY_KEY_ID" --issuer "$NOTARY_ISSUER_ID" || true
        die "notarization status is '${status:-unknown}', not Accepted"
    fi
    xcrun stapler staple "$app"
    xcrun stapler validate "$app"
}

# check-zip ZIP [signed]: unzip into a fresh folder and verify the result.
cmd_check_zip() {
    local zip=$1 mode=${2:-adhoc} scratch app details
    scratch=$(mktemp -d "$work_root/XXXXXX")
    ditto -x -k "$zip" "$scratch"
    app="$scratch/Orion2 Redone.app"
    [ -d "$app" ] || die "the zip does not contain 'Orion2 Redone.app'"
    cmd_verify_contents "$app"
    codesign --verify --strict --deep --verbose=2 "$app"
    if [ "$mode" = signed ]; then
        xcrun stapler validate "$app"
        details=$(spctl --assess --type execute --verbose=4 "$app" 2>&1) || { echo "$details" >&2; die "spctl rejected the app"; }
        echo "$details"
        case $details in *"source=Notarized Developer ID"*) ;; *) die "spctl did not report a notarized Developer ID" ;; esac
        details=$(codesign -dv "$app" 2>&1)
        case $details in *"Identifier=$BUNDLE_ID"*) ;; *) die "unexpected bundle identifier" ;; esac
        case $details in *"flags="*"runtime"*) ;; *) die "hardened runtime is missing" ;; esac
    fi
}

# cleanup: always safe to run; removes the keychain.
cmd_cleanup() {
    local line restore=()
    if [ -n "${RUNNER_TEMP:-}" ] && [ -f "$RUNNER_TEMP/keychains.orig" ]; then
        while IFS= read -r line; do [ -z "$line" ] || restore+=("$line"); done < "$RUNNER_TEMP/keychains.orig"
        security list-keychains -d user -s ${restore[@]+"${restore[@]}"} || true
        rm -f "$RUNNER_TEMP/keychains.orig"
    fi
    [ -z "${KEYCHAIN_PATH:-}" ] || security delete-keychain "$KEYCHAIN_PATH" 2>/dev/null || true
}

command=${1:-}
[ -n "$command" ] || die "usage: $0 require-env|verify-contents|min-os|keychain|sign|notarize|check-zip|cleanup ..."
shift
case $command in
    require-env) cmd_require_env "$@" ;;
    verify-contents) cmd_verify_contents "$@" ;;
    min-os) cmd_min_os "$@" ;;
    keychain) cmd_keychain ;;
    sign) cmd_sign "$@" ;;
    notarize) cmd_notarize "$@" ;;
    check-zip) cmd_check_zip "$@" ;;
    cleanup) cmd_cleanup ;;
    *) die "unknown command: $command" ;;
esac
