# Manual: Installation and file locations

You can put Orion2 Redone beside Master of Orion II or keep the two in separate
folders. Redone reads the original game files where they are installed; you
don't need to copy them. It uses its own `data/` folder for files that come with
Redone and keeps your saves and settings in a **personal files folder**.
You don't need to create or edit a config file to play.

Install your copy of Master of Orion II first. If you installed from CD, apply
the original game's 1.31 patch. Then follow the steps for your platform below.

## Windows

1. Extract the Redone ZIP into the original game folder **or** a separate
   folder of your choice. Keep Redone's `data/` folder beside `orion2re.exe`.
2. Open `orion2re.exe`, not the original game's launcher.

If the original files are beside `orion2re.exe` and the folder allows writes,
Redone normally keeps saves and settings beside the executable. This is called
**portable mode**. If you install separately or the original folder is read-only,
Redone uses your personal files folder instead. To open it, paste
`%LOCALAPPDATA%\orion2re` into File Explorer's address bar and press Enter.

## macOS

Extract the ZIP with Archive Utility and open **Orion2 Redone.app**. You can
keep the app beside the original game or move it elsewhere. The app carries its
own Redone files and always saves outside the bundle, even when it sits beside
the original game. Leave the files inside the app alone.

To find your personal files, choose **Go → Go to Folder…** in Finder
(Shift+Command+G), enter `~/Library/Application Support/orion2re/`, and press
Return. If macOS asks you to review the app, look in **System Settings → Privacy
& Security**.

### Updating from an earlier signed Mac app

This applies to the disk images from the [scottso/orion2re](https://github.com/scottso/orion2re/releases)
fork up to `v2.0.3-mac` and `v2.0.4-pre-release.0`. Those versions kept saves directly in
`~/Library/Application Support/orion2re/`. The game now reads them from the `saves/` folder inside it.
Close the game and copy `SAVE*.GAM`, `HOF.M2`, and `ORION2RE.RAC` into `saves/`. Settings,
`user.cfg`, and mods stay where they are.

## Linux

Run the Redone executable after building or installing the game. A writable
folder containing both the executable and the original game files normally
uses portable mode, just like on Windows. A separate or system-wide installation
normally saves to your personal files folder instead.

Open your home folder, turn on **Show Hidden Files** (often Ctrl+H), then open
`.local/share/orion2re/`. If you set `XDG_DATA_HOME` to an absolute path, look in
its `orion2re/` subfolder instead. For details on building and installing Redone,
see [Native Linux installation](#native-linux-installation).

## If Redone asks you to find the game

Redone checks beside its executable, then tries a previously chosen location
and looks for supported Steam, GOG, and Heroic installations. If it doesn't find
one, select the **installed Master of Orion II folder**, not the installer ZIP
or Redone's `data/` folder. On macOS you can also select the original game's app.
Redone remembers the location once startup succeeds.

In Steam, right-click the game in your Library and choose **Manage → Browse
local files** to see where it is installed. A translated or modified copy may
not be recognized automatically; try selecting it yourself. If Redone says its
own `base.zip` cannot be opened, re-extract or reinstall **Redone** instead.

## Find your saves and settings

Use the personal files folder shown for your platform above. In portable mode,
use the folder beside the Redone executable instead.

| What you need | Personal files folder | Portable mode |
| --- | --- | --- |
| Saves (`SAVE1.GAM`, etc.) | `saves/` | Beside the executable |
| In-game settings and optional config | Directly in the personal files folder | Beside the executable |
| Optional turn backups | `saves/backups/` | `saves/` |
| Logs and Windows crash reports | `logs/` and `crashes/` | `logs/` and `crashes/` beside the executable |

If a save no longer appears after an update or a move, it may still be in the
old folder. Close the game and **copy** it into the new save location without
overwriting newer saves. Redone does not move saves automatically.
See [Auto-backup](../user-facing-changes/interface.md#auto-backup) for how to
turn on backups and restore an earlier turn.

## Configuration and mods

You don't need a configuration file to play. To keep your own settings,
create `user.cfg` in the personal files folder shown above. In portable mode,
put it beside the Redone executable. Redone reads these files in order, skipping
any that are missing:

1. `data/orion2re.cfg` — the default configuration, when included.
2. `data/user.cfg` — an optional settings file in Redone's `data/` folder.
3. `user.cfg` in your personal files folder — your settings, applied last.

Redone does not read `orion2re.cfg` from beside the executable or from your
personal files folder. If you used such a copy before, move your custom
settings into `user.cfg`. Nightly ZIPs still omit `orion2re.cfg`.

Put add-on mods in `mods/` under the same folder as your optional config.
Shipped mods are kept separately in `data/mods/`.

## Advanced options

Most players do not need these options. Use `-` on Linux and macOS or `/` on
Windows (for example, `/print-paths`). Quote paths with spaces.

| Option | Use it to… |
| --- | --- |
| `-print-paths` | See the three locations Redone will use without playing or writing files. Look for `writable:` to find your personal files. |
| `-game-dir <path>` | Select the original game's folder or app for this launch only. |
| `-path-mode auto`, `-path-mode portable`, `-path-mode user` | Choose where saves and settings go. The default is `auto`; portable mode is not available for the macOS `.app`. |
| `-write-dir <path>` | Choose a different folder for your saves and settings in user mode. |
| `-data-dir <path>` | Point Redone to its own `data/` folder, the one containing `base.zip`. |
| `-no-dialog` | Report startup errors without opening the folder picker. |

If you have a split CD installation, `ORIONCD.INI` in the original game folder
can point to the folder containing the remaining files. Relative paths in that
file start from the original game folder.

## Native Linux installation

CMake installs the executable and router under the configured `bindir`, and project runtime assets under `<datadir>/orion2re/data/`. Original proprietary game files are never included. Build before installing:

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local
cmake --build build --target orion2re orion2re-router --parallel
cmake --install build --component Runtime
```

Use `DESTDIR` for package staging. The installation prefix is recorded at configure time; changing only `cmake --install --prefix` does not update the executable's data path. A router-only build installs only the router.

Redone uses `data/` beside the executable if it contains `base.zip`, or the
configured system data directory otherwise. It does not look for its own
`base.zip` in your personal files folder.

## Releasing the signed standalone macOS app

Maintainers build, sign, notarize, and publish the app as a disk image with the **Release standalone macOS app** workflow. It always runs on the `mac-app` branch, which must stay the repository's default branch because scheduled runs only start from the default branch. There are two kinds of build.

**Release builds** follow upstream's stable releases. Version 2.0.4, for example, is exactly upstream's 2.0.4 plus this fork's release tooling, published as `v2.0.4-mac` and marked Latest. The daily check (below) prepares one automatically when upstream publishes a new stable release (no draft or pre-release) that has no release build on the fork. Only releases newer than the newest `-mac` release count; older ones are never filled in. You can also start one by hand from the Actions tab: set `kind` to `release` and `version` to `2.0.4`. A manual start needs the branch `release/2.0.4` and no approval. The source is `release/X.Y.Z` when that branch exists on the fork. Push it, and wait for the **CI and packages** workflow (`ci.yml`) to pass for that exact commit; a real release run stops if CI is missing, still running, or failed (a dry run only reports it, and the daily check just waits). The full tests are not repeated for it. A manual start stops if the tag or release already exists, if upstream has no stable release `vX.Y.Z`, or if the branch does not contain upstream's tag.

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

The workflow signs with the hardened runtime, notarizes with Apple, staples the ticket, then puts the app and an Applications shortcut in a disk image (`Orion2-Redone-<version>-macos-universal2.dmg`). It signs, notarizes, and staples the image too, and attaches it and its `.sha256` file to the release. Users open the image and drag the app to Applications. The signing job only uses scripts and disk image files from the workflow's own commit on `mac-app`, never from the source it builds, and the jobs that build source have no secrets and a read-only token.

When GitHub has no Mac available, a pre-release can be made on an Apple silicon Mac instead, with the same scripts, checks, and notes. `tools/release_local.sh build` takes the tip of `mac-app` from GitHub, tests and builds it in a fresh clone, signs and notarizes the app and the image, and prints a folder. It publishes nothing. `tools/release_local.sh publish FOLDER` shows what would be published, and adding the tag publishes it. The list of Mac app changes in the notes leaves out merges, so give `build` a short text with `--summary FILE` when a merge changed something players should know. The start of the script says what it needs. Do not approve a waiting pre-release run as well: both would use the same tag.

The release notes say which kind of build it is, then have an **Install** section (what you need and how to install), a **What's new** section, and **About this build** (the exact upstream version and commit, and links). For an upstream release (`vX.Y.Z-mac`) **What's new** is upstream's changelog section for exactly `X.Y.Z` (`docs/content/changelog.md` at the built source), with the `### macOS` entries shown apart under **Mac app changes**, and links to upstream's changelog and release page. If the fork skipped upstream versions since the previous `-mac` release, their sections are included, newest first. Headings are moved down, relative links become absolute, `@mentions` and `#123` are neutralized or linked to the upstream repository, and the text is cut at a bullet if it gets long. A missing or empty section falls back to a list of upstream's commits since the previous release. For a pre-release it is the list of upstream commits since the newest earlier pre-release (or since the latest release), at most 50 with a link to the rest, then, if there was an earlier pre-release, the commits of the Mac app itself since it. Commit subjects are escaped. The run summary shows the same text, made by the same code.

The image window (background text, arrow, and icon positions) comes from the committed files `tools/dmg/background.tiff` and `tools/dmg/DS_Store`. To change it, edit and run `tools/dmg/make_layout.py` on a Mac, as described in that script, and commit the two files it writes. The workflow never runs that script.
