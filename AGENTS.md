# AGENTS.md — bell07 overlay

Working notes for AI agents contributing to this Gentoo overlay.

## Rules

- Regenerate a package's `Manifest` with `ebuild <path>/<pkg>-<ver>.ebuild
  manifest` - always from the real sources it fetches, never from a locally
  built `git archive` or hand-computed hashes: a forge's tag archive has
  different bytes than `git archive` of the same commit.
- Never commit a package change before its `Manifest` was regenerated that
  way, and commit the updated `Manifest` together with the ebuild in the
  same commit. When a tag is not on the remote yet, the fetch yields a 404:
  push the tag first, then regenerate, then commit.
- Pre-existing unrelated changes in the working tree are not part of a
  package commit; stage only the files belonging to the task.
- Renaming a package needs an entry in `profiles/updates/<quarter>-<year>`
  (`move <old-category>/<old-name> <new-category>/<new-name>`) in the same
  commit as the rename.
- Keep ebuilds and `metadata.xml` consistent with the upstream project's
  CMake options and documentation.

## Profile purposes

Leaf profiles (details and maintenance status:
`skills/overlay-maintenance/tasks/profile-maintenance/PROFILES.md`):

- `my_desktop_wayland`, `my_desktop_wayland_bin` - workstation default,
  Wayland: **all meta USE flags must work here**.
- `my_desktop_plasma` - KDE workstation experiment, not maintained.
- `my_desktop_xfce_wayland` - XFCE on Wayland, to be deleted soon.
- `my_bben_mn9`, `my_bben_mn9_buildhost` - HDMI stick for TV: multimedia
  + gaming, experimental.
- `my_rpi4_desktop`, `my_rpi4_desktop_buildhost` - Wayland Pi experiment:
  basis + gaming + multimedia + admin.
- `my_server`, `my_selinux_server` - headless; `gaming` will be enabled
  later (streaming via sunshine), so profiles must not force it off; the
  machine carries its own extensive `/etc/portage`.
- `my_switch_*` - arm64 gaming handheld with X/xfce, later.

Chain notes: `devices/rpi4` and `devices/switch` share `devices/arm64`
(no redundancy); `base` -> `base/portage` + `base/default`; a directory
without a `parent` file ends the chain.

## Conventions

- Packages of this overlay are **always testing** (`~<arch>` keywords;
  stable exists in `gentoo`). Their `package.accept_keywords` entries are
  versionless (`cat/pkg ~<arch>`). Live packages (`9999*`) have no keywords
  at all (`KEYWORDS=""`) and get `cat/pkg **`. Exception: packages from
  the switch overlay (that project does not follow the testing convention)
  keep version-pinned entries.
- Profile `package.accept_keywords` files do not allow wildcard atoms
  (`*games*/*` is rejected); wildcards are only valid in `/etc/portage`.
- Every system installs `app-misc/my-gentoo-config`, which ships
  `/etc/portage/package.accept_keywords/my-portage-config`
  (`*games*/*`): the upstream `games-*` tree is testing-accepted at
  machine level, outside this overlay.
- X consistency: on Wayland profiles keep `X` enabled where the
  version/slot actually used by the X11 apps has the flag (e.g.
  `dev-cpp/gtkmm X` in `targets/desktop/wayland`).

## Verification

- `repoman` is deprecated; use `dev-util/pkgdev` instead (`pkgdev manifest`
  regenerates a package's Manifest). Report missing tools to the maintainer
  instead of installing them.
