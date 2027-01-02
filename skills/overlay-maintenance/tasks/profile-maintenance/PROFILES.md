# Profile coverage

The `my-world-meta` USE flags select which software components a profile
needs. Resolver failures are only actionable when the leaf profile is
actually supported on this machine; profile scope decides whether a
dependency conflict is fixed or recorded as out of scope.

| Leaf profile(s) | Arch | Status / scope | Intent |
| --- | --- | --- | --- |
| `my_desktop_wayland`, `my_desktop_wayland_bin` | amd64 | maintained | workstation default: **all meta USE flags must work here** |
| `my_desktop_plasma` | amd64 | KDE experiment, not maintained | KDE on Wayland: no `X`, no `plasma-meta` display manager |
| `my_desktop_xfce_wayland` | amd64 | abandoned, to be deleted soon | XFCE on Wayland, used nowhere; conflicts can be ignored |
| `my_bben_mn9`, `my_bben_mn9_buildhost` | amd64 | experimental | HDMI stick for TV: multimedia + gaming |
| `my_rpi4_desktop`, `my_rpi4_desktop_buildhost` | arm64 | experiment | Wayland Pi: basis + gaming + multimedia + admin |
| `my_server`, `my_selinux_server` | amd64 | maintained | headless server; `gaming` is to be enabled later (streaming via sunshine) - the profile must not force it off; the machine carries its own extensive `/etc/portage` |
| `my_switch_desktop`, `my_switch_desktop_buildhost`, `my_switch_stage` | arm64 | deferred, later | Nintendo Switch gaming handheld with X/xfce; packages live in the switch overlay. `my_switch_stage` is deliberately minimal: it builds the plain @system without my-world-meta (the resolver probes `@system` for this leaf) and turns off the Switch hardware integration (`nintendo-switch-meta` bootstack/kernel/dock flags) |

## Chain layout (verified from the `parent` files)

- Every leaf: `gentoo:default/linux/<arch>/23.0[.../desktop]` -> `base`
  (-> `base/portage`, `base/default`) -> `targets/...` -> `devices/...`.
  The last listed parent in a `parent` file has the highest priority;
  a directory without a `parent` file ends the chain (there is no
  implicit parent).
- `devices/rpi4` and `devices/switch` both inherit `../arm64`; the
  shared arm64 settings live in `devices/arm64` (no redundancy).
- `devices/rpi4` -> `devices/arm64` (no parent file there, chain ends);
  `devices/amd64` also ends its own chain.
- The switch profiles inherit `switch:nintendo_switch/23.0[/desktop]`.
  The switch overlay is not registered in the host `repos.conf`; on the
  maintenance machine it lives at
  `/scripts/switch_gentoo/overlays/switch_overlay` - pass it with
  `--extra-repo switch=/scripts/switch_gentoo/overlays/switch_overlay`.

## Conventions

- **Overlay packages are always testing.** All ebuilds of this overlay
  carry `~<arch>` keywords only (stable exists in `gentoo`); the
  `package.accept_keywords` entries for them are versionless
  (`cat/pkg ~<arch>`). Live packages (`9999*`) are keyword-less
  (`KEYWORDS=""`) and get `cat/pkg **` instead. Exception: packages from
  the **switch overlay** do not follow the testing convention and keep
  version-pinned entries.
- **Profile files do not allow wildcard atoms.**
  `package.accept_keywords` in a profile rejects `*games*/*`
  (InvalidAtom, line dropped); wildcards are only valid in
  `/etc/portage` (user config).
- **Machine-level games acceptance.** Every system installs
  `app-misc/my-gentoo-config`, which ships
  `/etc/portage/package.accept_keywords/my-portage-config` containing
  `*games*/*` - the upstream `games-*` tree is testing-accepted on the
  machines themselves, outside the overlay.
- **VIDEO_CARDS for checks.** The clean resolver sandbox uses
  `VIDEO_CARDS="i915 intel radeon radeonsi amdgpu"` (Nvidia/nouveau is
  deliberately avoided); device profiles with their own `VIDEO_CARDS`
  in `make.defaults` (bben_mn9, rpi4) override this. Overridable with
  `--video-cards`.
- **Licenses are not an overlay task.** The sandbox uses
  `ACCEPT_LICENSE="*"`, so missing license acceptances (e.g. XMAME for
  `dosbox-staging`) are not reported as profile errors.
- **X consistency.** On Wayland profiles, keep `X` enabled where the
  version/slot actually used by the X11 apps has the flag (e.g.
  `dev-cpp/gtkmm X` in `targets/desktop/wayland`: slots 3.x carry the
  flag, 4.x does not). Do not "clean" such entries.

## Rules

- Resolver errors in deferred/not-used profiles are reported, not
  silently fixed by removing entries from `package.accept_keywords` or
  `package.mask`.
- Never remove or rewrite entries from the `devices/switch` or
  `my_switch_*` package.* files (deferred; switch overlay packages).
- Headless server profiles keep `-gui -mediacenter -X` but must not
  force `-gaming` (it will be turned on later).
- `my_selinux_server` inherits Gentoo's `features/selinux` profile:
  `use.force` sets `audit`, `caps`, `selinux` globally, and
  `package.use.force` forces `python` on `sys-libs/libselinux` and
  `sys-process/audit` (not a global `USE=python`). The check evaluates
  `use.force`/`use.mask` and `package.use.force`/`package.use.mask`
  along the profile chain and does not report those already-settled
  flags as USE changes.
- Old binhost contents are not checked: the sandbox disables
  `getbinpkg`/`usepkg` and clears `PORTAGE_BINHOST`, so resolution is
  strictly against the repository trees (no stale binary slot conflicts).
- Wayland profiles avoid `X` and `fontconfig` combinations that trigger
  `REQUIRED_USE` conflicts (KDE Plasma: `fontconfig? ( X )`).
