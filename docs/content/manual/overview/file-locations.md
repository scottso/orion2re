# Manual: File locations

The native game supports portable installations on Windows, macOS, and Linux. Linux also supports system-wide installations with per-user files following the [XDG Base Directory Specification](https://specifications.freedesktop.org/basedir-spec/latest/). macOS can also run as a [standalone app](#standalone-macos-app) that keeps your files in your Library folder.

## Portable mode

By default, the game keeps saves, settings, the Hall of Fame, and temporary files in the directory containing the executable. Configuration and mods live under `data/`. The game uses this directory regardless of the working directory of the launcher.

Optional backup copies of your turns are kept under `data/saves/`, separate from
your normal saves. See [Auto-backup](../user-facing-changes/interface.md#auto-backup)
for how to turn it on, find your backups, and restore an earlier turn.

`ORIONCD.INI` is optional. A readable path in it adds a fallback directory for original game files, such as a CD. If the original files are already in the game directory, no INI is needed.

On Linux, `ORION2RE_XDG=0` forces portable mode, even for a read-only installation. No XDG directories are consulted or created in that mode; the executable directory must be writable to save progress or settings. Windows and the portable macOS app keep their existing portable behavior and ignore the XDG mode controls.

## Standalone macOS app

On macOS there are two layouts.

- **Portable app.** `Orion2 Redone.app` sits beside the original game files. It works like portable mode above. This is the app in the release ZIP.
- **Standalone app.** The app holds the game's own data and finds the original files by itself. Your saves, settings, and mods live in your Library folder. The standalone app is not in the release ZIP. Build it from source with the `orion2re-standalone-app` target; see [Building the standalone macOS app](#building-the-standalone-macos-app).

The rest of this section is about the standalone app.

### Where things live

Inside the app, in `Contents/Resources/`, are the bundled mods and the default settings (`data/orion2re.cfg`). Do not edit them. They are replaced when you install a new version of the app.

Your own files go in `~/Library/Application Support/orion2re/`:

| Files | Location |
|---|---|
| Saves (`SAVE*.GAM`), `HOF.M2`, last custom race `ORION2RE.RAC` | `~/Library/Application Support/orion2re/` |
| Settings: `ORION2RE.SET`, `language.ini`, `user.cfg` | `~/Library/Application Support/orion2re/` |
| User mods | `~/Library/Application Support/orion2re/mods/` |
| Optional [auto-backup ZIPs](../user-facing-changes/interface.md#auto-backup) | `~/Library/Application Support/orion2re/saves/` |
| The remembered game folder, `game-folder.txt` | `~/Library/Application Support/orion2re/` |
| Logs | `~/Library/Logs/orion2re/logs/`, written only when the game is started with `-log` (always in debug builds) |
| Temporary file `TEMP.TMP` | `~/Library/Caches/orion2re/` |

The app creates these folders the first time it starts. To open the main folder in Finder, choose **Go > Go to Folder…** (Shift-Command-G) and enter `~/Library/Application Support/orion2re`.

Put personal settings in `user.cfg` and install user mods as `mods/<id>/` or `mods/<id>.zip`, as described under [Configuration and mods](#configuration-and-mods). A user mod replaces a bundled mod with the same ID.

The app never writes to the original game folder. It only reads from it. If the folder has a `LANGUAGE.INI`, the app uses it as the starting language until you change the language, which saves your own `language.ini` in `~/Library/Application Support/orion2re/`.

### Finding the original game files

The standalone app needs the original version 1.31 files from your own copy of the game. They must include `DIPLOMAT.LBX` and `PATCH13.LBX`. A folder that has only `DIPLOMAT.LBX` is an unpatched game and is not accepted.

At startup the app looks for the files in this order:

1. The folder it remembered from last time, if it still has the files.
2. A GOG install: an app named `Master of Orion 2` (or `Master of Orion II`) in `/Applications` or `~/Applications`. An app that contains the GOG game's `goggame-1207661633.info` file also counts. The app looks inside it for a `game` folder, or for a Boxer game box.
3. A Steam install, under `~/Library/Application Support/Steam`. The app reads Steam's library list and looks for the game (Steam app 410980) in each library.
4. The folder `~/.local/share/orion2re/game`.

The first folder that works is remembered in `game-folder.txt`, so later starts are quick.

If none of these works, the app explains what is missing and shows a window to choose the game. Choose the Master of Orion 2 app, or the folder that holds the game files. If your choice is missing a file, the app tells you which one and asks again. Choose **Quit** or cancel to leave without starting the game.

!!! note "Steam is untested"
    The Steam layout has not been tried with a real Steam install. If the app does not find your Steam copy, choose the folder by hand.

To make the app look again, quit it and delete `game-folder.txt` from the folder above. The next start repeats the search. You can also start the executable with `-game-dir "<folder>"` to use a folder that holds the game files for one run. That folder is not remembered.

### Copying existing saves

The first time the standalone app starts with no saves of its own, it looks for `SAVE*.GAM` files next to the game files it found. It also looks at the top level of the app that holds them and at the folder that holds that app. If it finds some, it asks whether to copy them. Choose the folder to copy from if there are several. The original files stay where they are and are not changed.

The app never replaces a save it already has. If the copy fails, you are told, nothing is left half copied, and you are asked again at the next start. If you choose Don't Copy, it does not ask again. To copy saves later, quit the game and copy your `SAVE*.GAM` files into `~/Library/Application Support/orion2re/` yourself. Copy `HOF.M2` too if you want your Hall of Fame. Only `SAVE*.GAM` files are copied for you. The question is not asked when you start the game with `-game-dir`.

### Building the standalone macOS app

Configure a release build, then build the standalone target:

```sh
cmake --preset osx-release
cmake --build --preset osx-release --target orion2re-standalone-app --parallel
```

The app is created as `Orion2 Redone.app` in the `standalone/` folder inside the build folder. It needs Python 3 at build time. The build never copies anything into a game folder, and `ORION2RE_GAME_DIR` is ignored on macOS. The build also gives the app an ad-hoc signature.

### Releasing the signed standalone macOS app

Maintainers build, sign, notarize, and publish the app as a disk image with the **Release standalone macOS app** workflow. It always runs on the `mac-app` branch, which must stay the repository's default branch because scheduled runs only start from the default branch. There are two kinds of build.

**Release builds** follow upstream's stable releases. Version 2.0.4, for example, is exactly upstream's 2.0.4 plus the standalone app code, published as `v2.0.4-mac` and marked Latest. The daily check (below) prepares one automatically when upstream publishes a new stable release (no draft or pre-release) that has no release build on the fork. Only releases newer than the newest `-mac` release count; older ones are never filled in. You can also start one by hand from the Actions tab: set `kind` to `release` and `version` to `2.0.4`. A manual start needs the branch `release/2.0.4` and no approval. The source is `release/X.Y.Z` when that branch exists on the fork. Push it, and wait for the **CI and packages** workflow (`ci.yml`) to pass for that exact commit; a real release run stops if CI is missing, still running, or failed (a dry run only reports it, and the daily check just waits). The full tests are not repeated for it. A manual start stops if the tag or release already exists, if upstream has no stable release `vX.Y.Z`, or if the branch does not contain upstream's tag.

If the branch does not exist, the daily check derives the source itself. It makes one commit on top of upstream's tag `vX.Y.Z`, as `github-actions[bot]`, with a three-way merge: the base is the newest upstream `main` commit that `mac-app` contains, ours is the tag, theirs is `mac-app`. Whatever upstream changed between that base and the tag comes from the tag, and what `mac-app` changed since the base comes from `mac-app`, so the result has no upstream code newer than the tag. This works whether the tag is newer than, equal to, or older than that base commit. The `VERSION` file must equal `X.Y.Z`. `.github/workflows` is exactly `mac-app`'s (see below), not upstream's from the tag. Any other conflict stops the run with the conflicting files listed, before anyone is asked to approve, and the same tag is not tried again until `mac-app` has a new commit or someone starts the workflow by hand. When it conflicts (for example, a release older than the upstream code in `mac-app`), make the branch by hand:

```sh
git fetch origin --tags
git switch -c release/X.Y.Z vX.Y.Z
git merge --no-commit --no-ff mac-app   # or cherry-pick or apply the diff origin/main..mac-app
# resolve conflicts, keep VERSION at X.Y.Z, leave .github/workflows/release-macos-app.yml out
git commit -S
git push <fork> release/X.Y.Z
```

The branch must contain no upstream code newer than `vX.Y.Z`, and its `VERSION` file must say `X.Y.Z`. The release is tagged on the exact commit that was built, so the tag holds the source: an existing branch's tip, or the derived commit. A derived commit is not pushed as a branch. Pushes made with the workflow's own token do not start CI, so a derived source has no CI run; the workflow runs the full ASan test suite itself before signing anything.

**Pre-releases** follow upstream's `main` branch, checked once a day at 10:30 PM UTC-5 (11:30 PM during daylight saving time; GitHub can start scheduled runs late). They are named after the version the app reports, the `VERSION` file at the upstream commit that is built (it must be a plain `X.Y.Z`; the run stops otherwise), and tagged `vX.Y.Z-pre-release.N`, for example `v2.0.4-pre-release.0`, `v2.0.4-pre-release.1`. They are published as GitHub pre-releases that are never marked Latest. The number starts at 0 for each new `VERSION` and always moves up. The notes say which upstream release the build is newer than; if upstream's `main` has newer commits that still say the released version, the tag keeps that version (`v2.0.3-pre-release.1`) and the notes say so. The source is `mac-app` merged with upstream `main` at that moment, and the run stops if the merged `VERSION` differs from the tag. A pre-release happens only when upstream `main` has a commit that no published pre-release has, and never when `main` is the latest release commit itself. Several new commits make one build. A manual start with `kind` set to `main` also builds when `mac-app` has changed since the last pre-release. Pre-releases made under the first name, `vX.Y.Z-main.N`, still count as built (through the marker in their notes), but their numbers are not used.

Requests from the daily check, pre-releases and upstream releases alike, only happen with your approval. The daily check costs nothing and uses no secrets. When it finds something to build, a preparation job (no secrets, read-only) first makes the source commit: it merges upstream `main` into `mac-app`, or derives the release. A conflict stops the run there, visibly, and nobody is asked. Otherwise the run waits for approval of the environment `main-release`. The run's summary says whether it is an upstream release build or a main build, the version, the upstream commit, the `mac-app` commit, and for a release whether the branch exists or was derived. It also shows the "What's new" text that the release notes will get (see below), and for a pre-release the proposed tag. Nothing is built, signed, or published until the reviewer approves, and then no second approval is needed. A newer request of the same kind cancels one that is still waiting (a newer upstream commit for `main`, a newer release tag for releases). A run that has been approved is never cancelled. If a request is rejected, expires, or fails, the same upstream commit (or release tag and commit) is not asked about again until a newer one arrives or someone starts the workflow by hand. When upstream `main` is the release commit itself, only the release is requested. When upstream bumps `VERSION`, numbering restarts at `.0` for the new version. GitHub fails a run that is not approved within 35 days. The final tag number is decided when the release is published, so a long wait cannot clash with another release.

The merge or derivation is made in the workflow as a commit by `github-actions[bot]` and is published only as the tag of the release, so the tag holds the exact source that was built. Pushed this way, the commit is not marked Verified. GitHub refuses to let the workflow's token push a workflow file that does not exist, with the same path and the same content, on a branch of the repository (the documented rule for the `workflow` scope of OAuth tokens: "Workflow files can be committed without this scope if the same file (with both the same path and contents) exists on another branch in the same repository"; the workflow token behaves alike, which is inferred from the error it gets). So both kinds of source carry `mac-app`'s `.github/workflows` folder exactly: a pre-release merge takes it from `mac-app` (its first parent) and ignores upstream's changes to workflow files, and a derived release takes it from `mac-app` too. The release notes list how those files differ from upstream's. Any other conflict stops the run and nothing is published. If `mac-app` already contains the upstream commit of a pre-release, the build is of `mac-app` itself. Whether GitHub also looks at the workflow files of the new parent commit (upstream's) is not documented; the first runs show it.

Because the rule depends on what is on the branch at push time, a run that carries `mac-app`'s workflows stops, with the message "mac-app's workflow files changed since this run was started; start a new one", if `mac-app`'s `.github/workflows` folder now differs from the run's. It checks at the start of the build, again just before signing, and again before the tag is pushed. Changes to other files do not matter. Releases from an existing `release/X.Y.Z` branch are not checked.

A dry run (`dry_run`, on by default for manual starts) builds the app and an ad-hoc disk image, uploads the image as a workflow artifact, and publishes nothing. It uses no secrets and needs no approval.

Every build runs the packaging and build-tool tests before anything is signed. The full ASan test suite also runs for pre-releases and derived releases, because those sources have not been through CI; it is skipped for a release from an existing, pushed branch, because CI already ran it there. A failing test or merge stops the run, and nothing is published.

Set up in the repository settings, once:

- Environment `signing`: restrict deployment branches to `mac-app` and add these secrets: `MACOS_CERT_P12_BASE64`, `MACOS_CERT_PASSWORD`, `APPLE_TEAM_ID`, `NOTARY_KEY_P8_BASE64`, `NOTARY_KEY_ID`, and `NOTARY_ISSUER_ID`. The certificate must be a Developer ID Application certificate for that team.
- Environment `main-release`: no secrets. Add yourself as a required reviewer, leave self-review allowed, and restrict deployment branches to the selected branch `mac-app`. A pre-release stops with an error if the environment is missing, has no required reviewer, or allows other branches, because GitHub would otherwise create it or skip the wait without any warning.

The workflow signs with the hardened runtime, notarizes with Apple, staples the ticket, then puts the app and an Applications shortcut in a disk image (`Orion2-Redone-<version>-macos-arm64.dmg`). It signs, notarizes, and staples the image too, and attaches it and its `.sha256` file to the release. Users open the image and drag the app to Applications. The signing job only uses scripts and disk image files from the workflow's own commit on `mac-app`, never from the source it builds, and the jobs that build source have no secrets and a read-only token.

The release notes say which kind of build it is, then have an **Install** section (what you need and how to install), a **What's new** section, and **About this build** (the exact upstream version and commit, and links). For an upstream release (`vX.Y.Z-mac`) **What's new** is upstream's changelog section for exactly `X.Y.Z` (`docs/content/changelog.md` at the built source), with the `### macOS` entries shown apart under **Mac app changes**, and links to upstream's changelog and release page. If the fork skipped upstream versions since the previous `-mac` release, their sections are included, newest first. Headings are moved down, relative links become absolute, `@mentions` and `#123` are neutralized or linked to the upstream repository, and the text is cut at a bullet if it gets long. A missing or empty section falls back to a list of upstream's commits since the previous release. For a pre-release it is the list of upstream commits since the newest earlier pre-release (or since the latest release), at most 50 with a link to the rest, then, if there was an earlier pre-release, the commits of the Mac app itself since it. Commit subjects are escaped. The run summary shows the same text, made by the same code.

The image window (background text, arrow, and icon positions) comes from the committed files `tools/dmg/background.tiff` and `tools/dmg/DS_Store`. To change it, edit and run `tools/dmg/make_layout.py` on a Mac, as described in that script, and commit the two files it writes. The workflow never runs that script.

## XDG mode on Linux

XDG mode is selected when:

- `ORION2RE_XDG=1` is set (any nonempty value other than `0` enables it);
- an `xdg` marker exists next to the executable; or
- the executable directory is not writable, as in a system-wide installation.

The environment override takes precedence over the marker and automatic detection.

| Files | Location | Default |
|---|---|---|
| Configuration: `ORION2RE.SET`, `language.ini`, `user.cfg`, user `orion2re.cfg` | `$XDG_CONFIG_HOME/orion2re/` | `~/.config/orion2re/` |
| Saves, `HOF.M2`, last custom race `ORION2RE.RAC` | `$XDG_DATA_HOME/orion2re/` | `~/.local/share/orion2re/` |
| Optional [auto-backup ZIPs](../user-facing-changes/interface.md#auto-backup) | `$XDG_DATA_HOME/orion2re/saves/` | `~/.local/share/orion2re/saves/` |
| User mods | `$XDG_DATA_HOME/orion2re/mods/` | `~/.local/share/orion2re/mods/` |
| Debug and sanitizer logs | `$XDG_STATE_HOME/orion2re/logs/` | `~/.local/state/orion2re/logs/` |
| Temporary file `TEMP.TMP` | `$XDG_CACHE_HOME/orion2re/` | `~/.cache/orion2re/` |

Empty or relative XDG home-directory values fall back to the defaults under `$HOME`. Relative entries in `$XDG_DATA_DIRS` are ignored. New user directories are created with private permissions (`0700`); existing directory permissions are not changed.

### Configuration and mods

Put personal settings in `user.cfg` in your configuration directory. It is loaded automatically after the main configuration if present, so you do not need to copy the installed `data/orion2re.cfg`. A user copy of `orion2re.cfg`, if present, still takes precedence over the installed main configuration. Both `user.cfg` and included `.cfg` files are searched in the user configuration directory first; private mod configuration stays inside its package.

Install user mods as `mods/<id>/` or `mods/<id>.zip` under the user data directory. A user package replaces an installed package with the same ID; other installed packages remain available. Do not install both directory and ZIP forms of the same ID. Enable packages in your configuration as described in [Using mods](../legacy-modding/index.md).

### Original game files

Provide the original version 1.31 game files from your own legitimate copy. For loose original files, the search order is:

1. the resolved runtime-data directory (normally the executable directory, or the system data directory for an installed game);
2. the executable directory, if different;
3. `$XDG_DATA_HOME/orion2re/game/`;
4. `$XDG_DATA_HOME/orion2re/` as a convenience fallback;
5. `orion2re/game/` under each absolute `$XDG_DATA_DIRS` entry (default `/usr/local/share` and `/usr/share`);
6. the optional CD path supplied by `ORIONCD.INI`.

The recommended location is `~/.local/share/orion2re/game/`. `ORIONCD.INI` and the initial `language.ini` are found beside the executable, in the installed data directory, or alongside original files in the XDG locations. Once you change the language, your configuration-directory copy takes precedence.

### Switching modes

Files are not moved automatically. Before switching to XDG mode, copy `SAVE*.GAM`, `HOF.M2`, and `ORION2RE.RAC` into the user data directory, and `ORION2RE.SET`, `language.ini`, `user.cfg`, and any customized `orion2re.cfg` into the user configuration directory. Copy them back to their portable locations to switch back. Keep backups when switching.

## Native Linux installation

CMake installs the executable and router under the configured `bindir`, and project runtime assets under `<datadir>/orion2re/data/`. Original proprietary game files are never included. Build before installing:

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local
cmake --build build --target orion2re orion2re-router --parallel
cmake --install build --component Runtime
```

Use `DESTDIR` for package staging. The installation prefix is recorded at configure time; changing only `cmake --install --prefix` does not update the executable's data path. A router-only build installs only the router.

Runtime assets are loaded beside the executable when `data/base.zip` is present, otherwise from the configured system data directory. The game does **not** automatically select a runtime tree from the user's home directory, even in XDG mode. Use the configuration and mod layers for user customization instead.
