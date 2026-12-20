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

**Release builds** follow upstream's stable releases. Version 2.0.3, for example, is exactly upstream's 2.0.3 plus the standalone app code, published as `v2.0.3-mac` and marked Latest. Start one by hand from the Actions tab: set `kind` to `release` and `version` to `2.0.3`. It takes its source from the branch `release/2.0.3` and needs no approval. Push the branch first and wait for the **CI and packages** workflow (`ci.yml`) to pass for that exact commit; a real release run stops if CI is missing, still running, or failed (a dry run only reports it). The run stops if the tag or release already exists, if upstream has no stable release `v2.0.3`, or if the branch does not contain upstream's tag.

To prepare the branch for a new upstream release `X.Y.Z`, start from upstream's tag and apply the app code:

```sh
git fetch origin --tags
git switch -c release/X.Y.Z vX.Y.Z
git merge --no-commit --no-ff mac-app   # or cherry-pick or apply the diff origin/main..mac-app
# resolve conflicts, keep VERSION at X.Y.Z, leave .github/workflows/release-macos-app.yml out
git commit -S
git push <fork> release/X.Y.Z
```

The branch must contain no upstream code newer than `vX.Y.Z`. Its `VERSION` file must say `X.Y.Z`. The release is tagged on that branch's commit, so the tag is the exact source that was built.

**Main builds** follow upstream's `main` branch, once a day at 10:30 PM UTC-5 (11:30 PM during daylight saving time; GitHub can start scheduled runs late). They are tagged `v<latest upstream release>-main.<N>`, for example `v2.0.3-main.0`, `v2.0.3-main.1`, and published as pre-releases that are never marked Latest. The number starts at 0 for each new upstream release and always moves up. The source is `mac-app` merged with upstream `main` at that moment. The app inside may show upstream's next version number, because `VERSION` on upstream `main` is ahead of the last release. A main build happens only when upstream `main` has a commit that no published main build has. Several new commits make one build. A manual start with `kind` set to `main` also builds when `mac-app` has changed since the last main build.

Main builds only happen with your approval. The daily check costs nothing and uses no secrets. When it finds something to build, it checks that upstream `main` merges into `mac-app` without conflicts outside the workflow files, and opens a run that waits for approval. The run's summary lists the new upstream commits and the proposed tag. Nothing is built, signed, or published until the reviewer approves it, and then no second approval is needed. A newer upstream commit cancels a request that is still waiting. A run that has been approved is never cancelled. If a request is rejected, expires, or fails, the same upstream commit is not asked about again until a newer commit arrives or someone starts the workflow by hand. GitHub fails a run that is not approved within 35 days. The final tag number is decided when the release is published, so a long wait cannot clash with another release.

The merge is made in the workflow as a commit by `github-actions[bot]` and is published as the tag of the release, so the tag holds the exact source that was built. The merge takes `.github/workflows` from `mac-app` and ignores upstream's changes to workflow files; any other conflict stops the run and nothing is published. If `mac-app` already contains the upstream commit, the build is of `mac-app` itself.

A dry run (`dry_run`, on by default for manual starts) builds the app and an ad-hoc disk image, uploads the image as a workflow artifact, and publishes nothing. It uses no secrets and needs no approval.

Both kinds run the packaging and build-tool tests before anything is signed. Main builds also run the full ASan test suite, because the merge has not been through CI. Release builds do not repeat it, since CI already ran it on the pushed release branch. A failing test or merge stops the run, and nothing is published.

Set up in the repository settings, once:

- Environment `signing`: restrict deployment branches to `mac-app` and add these secrets: `MACOS_CERT_P12_BASE64`, `MACOS_CERT_PASSWORD`, `APPLE_TEAM_ID`, `NOTARY_KEY_P8_BASE64`, `NOTARY_KEY_ID`, and `NOTARY_ISSUER_ID`. The certificate must be a Developer ID Application certificate for that team.
- Environment `main-release`: no secrets. Add yourself as a required reviewer, leave self-review allowed, and restrict deployment branches to the selected branch `mac-app`. A main build stops with an error if the environment is missing, has no required reviewer, or allows other branches, because GitHub would otherwise create it or skip the wait without any warning.

The workflow signs with the hardened runtime, notarizes with Apple, staples the ticket, then puts the app and an Applications shortcut in a disk image (`Orion2-Redone-<version>-macos-arm64.dmg`). It signs, notarizes, and staples the image too, and attaches it and its `.sha256` file to the release. Users open the image and drag the app to Applications. The signing job only uses scripts and disk image files from the workflow's own commit on `mac-app`, never from the source it builds, and the jobs that build source have no secrets and a read-only token.

The release notes say which kind of build it is, the exact upstream version and commit, and a link to what changed since the previous build.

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
