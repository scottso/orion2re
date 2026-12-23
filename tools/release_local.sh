#!/bin/bash
# Build, sign and publish a pre-release of the Mac app on this Mac, without GitHub's runners.
# It makes what release-macos-app.yml makes for a "main" build, with the same scripts.
#
#   tools/release_local.sh build                 test, build, sign and notarize; publishes nothing
#   tools/release_local.sh build --no-notarize   the same without Apple's notary service; cannot be published
#   tools/release_local.sh build --summary FILE  put FILE's Markdown above the list of Mac app changes. That list
#                                                leaves out merges, so describe here what a merge changed
#   tools/release_local.sh publish FOLDER        show what would be published
#   tools/release_local.sh publish FOLDER TAG    push that tag and create the GitHub pre-release
#
# The source is the tip of mac-app on GitHub, in a fresh clone: uncommitted changes are never built.
# Needs a Developer ID Application certificate in the keychain and, once, notary credentials:
#   xcrun notarytool store-credentials orion2re-notary --key KEY.p8 --key-id ID --issuer ID
set -euo pipefail

FORK=${FORK_REPO:-scottso/orion2re}
UPSTREAM=orion2re/orion2re
BRANCH=mac-app
export NOTARY_PROFILE=${NOTARY_PROFILE:-orion2re-notary}
# Upstream's minimums (ci.yml). A different Xcode must not raise them unnoticed.
MIN_OS_INTEL=10.15
MIN_OS_ARM=11.0
APP="Orion2 Redone.app"
repo=$(cd "$(dirname "$0")/.." && pwd)

die() { echo "error: $*" >&2; exit 1; }
step() { echo "== $*"; }
sha256() { shasum -a 256 "$1" | cut -d' ' -f1; }
# field NAME: one value of NAME=value lines on standard input.
field() { sed -n "s/^$1=//p"; }

# The step's output goes to a log; its end is shown if the step fails.
logged() {
    local name=$1
    shift
    "$@" > "$work/logs/$name.log" 2>&1 || { tail -n 40 "$work/logs/$name.log" >&2; die "$name failed, see $work/logs/$name.log"; }
}

clone_source() {
    local path mode type sha
    git clone --quiet --no-checkout "$repo" "$src"
    git -C "$src" checkout --quiet --detach "$commit"
    # The libraries, at the commits the source pins, from this checkout's copies.
    while read -r mode type sha path; do
        [ "$type" = commit ] || continue
        git clone --quiet --no-checkout "$repo/$path" "$src/$path"
        git -C "$src/$path" checkout --quiet --detach "$sha"
    done < <(git -C "$src" ls-tree -r "$commit")
    [ -z "$(git -C "$src" status --porcelain --untracked-files=all)" ] || die "the clone differs from $commit"
}

run_tests() {
    cmake --preset osx-debug-asan-tests
    cmake --build --preset osx-debug-asan-tests --parallel "$jobs"
    SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy ASAN_OPTIONS=halt_on_error=1 \
        UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
        ctest --preset osx-debug-asan-tests --no-tests=error --parallel "$jobs"
}

build_app() {
    python3 -m unittest discover -s tests/packaging
    python3 -m unittest discover -s tests/build_tools
    cmake --preset osx-release
    cmake --build --preset osx-release --target orion2re-app --parallel "$jobs"
}

# check_signed FILE: signed by our certificate, whether or not it is notarized.
check_signed() {
    local details
    codesign --verify --strict --verbose=2 "$1"
    details=$(codesign -dvv "$1" 2>&1)
    case $details in *"Authority=Developer ID Application:"*) ;; *) die "$1 has no Developer ID signature" ;; esac
    case $details in *"Timestamp="*) ;; *) die "$1 has no secure timestamp" ;; esac
}

cmd_build() {
    local notarize=yes summary="" identities upstream_sha version upstream_tag number tag name dmg app tests_pid app_pid arch want mode=signed
    while [ $# -gt 0 ]; do
        case $1 in
            --no-notarize) notarize=no; mode=adhoc ;;
            --summary)
                [ -s "${2:-}" ] || die "--summary needs a file with text in it"
                # Full path: the build changes folders.
                summary="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
                shift
                ;;
            *) die "unknown option: $1" ;;
        esac
        shift
    done
    [ "$(uname -sm)" = "Darwin arm64" ] || die "this needs an Apple silicon Mac"

    step "Checking the certificate and the source"
    identities=$(security find-identity -v -p codesigning | grep '"Developer ID Application:' || true)
    [ "$(printf '%s\n' "$identities" | grep -c .)" = 1 ] || die "expected exactly one Developer ID Application certificate"
    CODESIGN_IDENTITY=$(printf '%s' "$identities" | awk '{ print $2 }')
    KEYCHAIN_PATH=$(security default-keychain -d user | sed -e 's/^[[:space:]]*"//' -e 's/"$//')
    export CODESIGN_IDENTITY KEYCHAIN_PATH
    if [ "$notarize" = yes ]; then
        xcrun notarytool history --keychain-profile "$NOTARY_PROFILE" >/dev/null ||
            die "no working notary credentials named $NOTARY_PROFILE; see the top of this script"
    fi
    git -C "$repo" fetch --quiet --no-tags "https://github.com/$FORK" "refs/heads/$BRANCH"
    commit=$(git -C "$repo" rev-parse FETCH_HEAD)
    git -C "$repo" fetch --quiet --no-tags "https://github.com/$UPSTREAM" refs/heads/main
    upstream_sha=$(git -C "$repo" merge-base "$commit" FETCH_HEAD)
    [ "$upstream_sha" = "$(git -C "$repo" rev-parse FETCH_HEAD)" ] ||
        echo "note: upstream main has newer commits that $BRANCH does not have yet"
    version=$(git -C "$repo" show "$commit:VERSION")
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "unexpected VERSION '$version'"
    upstream_tag=$(gh release view --repo "$UPSTREAM" --json tagName --jq .tagName)

    mkdir -p "$repo/out/local-release"
    work=$(mktemp -d "$repo/out/local-release/$version-$(git -C "$repo" rev-parse --short "$commit")-XXXXXX")
    src="$work/src"
    mkdir "$work/logs" "$work/stage"
    echo "commit $commit, upstream $upstream_sha, folder $work"
    clone_source

    step "Testing and building (logs in $work/logs)"
    # Two builds at once, sharing the processor cores.
    jobs=$(( $(sysctl -n hw.ncpu) / 2 ))
    export jobs ORION2RE_GAME_DIR='' CC=/usr/bin/clang CXX=/usr/bin/clang++
    export -f run_tests build_app
    cd "$src"
    logged tests bash -euo pipefail -c run_tests & tests_pid=$!
    logged app bash -euo pipefail -c build_app & app_pid=$!
    # On a failure the other build is left to finish, so nothing keeps running in the background.
    local failed=no
    wait "$tests_pid" || failed=yes
    wait "$app_pid" || failed=yes
    [ "$failed" = no ] || die "tests or build failed; nothing was signed"
    [ -z "$(git status --porcelain --untracked-files=all)" ] || die "the build changed the source"
    grep 'tests passed' "$work/logs/tests.log"

    step "Signing"
    app="$work/stage/$APP"
    ditto --norsrc --noextattr --noqtn --noacl "out/build/Darwin/osx-release/$APP" "$app"
    tools/sign_macos_app.sh verify-contents "$app"
    for arch in "x86_64 $MIN_OS_INTEL" "arm64 $MIN_OS_ARM"; do
        want=${arch#* }
        [ "$(tools/sign_macos_app.sh min-os "$app" "${arch% *}")" = "$want" ] ||
            die "the ${arch% *} app does not have macOS $want as its minimum"
    done
    logged sign-app tools/sign_macos_app.sh sign "$app"
    [ "$notarize" = no ] || logged notarize-app tools/sign_macos_app.sh notarize "$app"

    # The number is only a proposal: publish checks it again.
    number=$(python3 -I tools/release_plan.py next-number --repo "$FORK" --upstream-repo "$UPSTREAM" --kind main --version "$version")
    tag=$(printf '%s\n' "$number" | field tag)
    name="Orion2-Redone-${tag#v}-macos-universal2.dmg"
    [ "$notarize" = yes ] || name="Orion2-Redone-${tag#v}-macos-universal2-not-notarized.dmg"
    mkdir "$work/dist"
    dmg="$work/dist/$name"
    logged make-dmg tools/sign_macos_app.sh make-dmg "$app" "$dmg"
    logged sign-dmg tools/sign_macos_app.sh sign-dmg "$dmg"
    [ "$notarize" = no ] || logged notarize-dmg tools/sign_macos_app.sh notarize "$dmg"

    step "Checking the finished disk image"
    check_signed "$app"
    check_signed "$dmg"
    logged check-dmg tools/sign_macos_app.sh check-dmg "$dmg" "$mode"
    (cd "$work/dist" && shasum -a 256 "$name" > "$name.sha256")
    python3 -I tools/release_plan.py notes --kind main --repo "$FORK" --upstream-repo "$UPSTREAM" \
        --version "$version" --upstream-sha "$upstream_sha" --app-sha "$commit" \
        --min-os-intel "$MIN_OS_INTEL" --min-os-arm "$MIN_OS_ARM" \
        --previous "$(printf '%s\n' "$number" | field previous_upstream)" \
        --previous-app "$(printf '%s\n' "$number" | field previous_app)" \
        --upstream-tag "$upstream_tag" --source-sha "$commit" --source-kind merge \
        --summary-file "$summary" --output "$work/notes.md"
    printf '%s\n' "tag=$tag" "version=$version" "commit=$commit" "image=$name" "sha256=$(sha256 "$dmg")" \
        "notarized=$notarize" > "$work/release.txt"
    cd "$repo"
    # Only this run's own clone and staging copy; the image, notes and logs stay.
    rm -rf "$src" "$work/stage"

    step "Done. Nothing was published."
    echo "Disk image: $dmg"
    echo "Notes:      $work/notes.md"
    [ -n "$summary" ] || echo "            They have no summary; add one with --summary if players should know about a change made in a merge."
    if [ "$notarize" = yes ]; then
        echo "Next:       tools/release_local.sh publish '$work'"
    else
        echo "It is not notarized, so it cannot be published."
    fi
}

cmd_publish() {
    local folder=${1:-} confirmed=${2:-} info tag version commit image dmg title url live
    [ -n "$folder" ] && [ -f "$folder/release.txt" ] || die "give the folder that 'build' printed"
    info=$(cat "$folder/release.txt")
    tag=$(printf '%s\n' "$info" | field tag)
    version=$(printf '%s\n' "$info" | field version)
    commit=$(printf '%s\n' "$info" | field commit)
    image=$(printf '%s\n' "$info" | field image)
    dmg="$folder/dist/$image"
    [ "$(printf '%s\n' "$info" | field notarized)" = yes ] || die "this build is not notarized, so it cannot be published"
    [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+-pre-release\.[0-9]+$ ]] || die "unexpected tag '$tag'"
    [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || die "unexpected commit '$commit'"
    [ "$(sha256 "$dmg")" = "$(printf '%s\n' "$info" | field sha256)" ] || die "the disk image changed since it was built"
    "$repo/tools/sign_macos_app.sh" check-dmg "$dmg" signed >/dev/null

    title="Orion2 Redone $version pre-release ${tag##*.} for macOS (unofficial)"
    echo "Repository: $FORK"
    echo "Tag:        $tag at $commit"
    echo "Title:      $title"
    echo "File:       $dmg"
    echo "Notes:      $folder/notes.md"
    if [ -z "$confirmed" ]; then
        echo "Nothing was published. To publish: tools/release_local.sh publish '$folder' $tag"
        return
    fi
    [ "$confirmed" = "$tag" ] || die "the tag to publish is $tag, not $confirmed"
    live=$(python3 -I "$repo/tools/release_plan.py" next-number --repo "$FORK" --upstream-repo "$UPSTREAM" \
        --kind main --version "$version" | field tag)
    [ "$live" = "$tag" ] || die "another release was published since this build (the next tag is $live); build again"
    git -C "$repo" fetch --quiet --no-tags "https://github.com/$FORK" "refs/heads/$BRANCH"
    git -C "$repo" merge-base --is-ancestor "$commit" FETCH_HEAD || die "$commit is no longer on $BRANCH"

    url="git@github.com:$FORK.git"
    git -C "$repo" push --quiet "$url" "$commit:refs/tags/$tag"
    if ! gh release create "$tag" --repo "$FORK" --verify-tag --prerelease --latest=false --title "$title" \
        --notes-file "$folder/notes.md" "$dmg" "$dmg.sha256"; then
        die "the release was not completed. The tag $tag is on GitHub; look at https://github.com/$FORK/releases before trying again"
    fi
}

command=${1:-}
[ -n "$command" ] || die "usage: $0 build [--no-notarize] [--summary FILE] | publish FOLDER [TAG]"
shift
case $command in
    build) cmd_build "$@" ;;
    publish) cmd_publish "$@" ;;
    *) die "unknown command: $command" ;;
esac
