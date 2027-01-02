# Task: profile maintenance (package.*)

## Objective

Keep the overlay's `profiles/**/package.*` files current: every
`package.accept_keywords` entry matches the current tree state per the
version rules below, stale `package.use`/`package.mask` entries are
reported, and `app-misc/my-world-meta` resolves for every supported leaf
profile.

## Context

- Script: `tasks/profile-maintenance/scripts/maintain_profiles.py`
  (shared library `lib/overlaydb.py`).
- Scope: `PROFILES.md` records which leaf profiles are maintained,
  not used, or deferred. Deferred profiles (switch) are reported, never
  silently changed.
- Machine independence: all analysis and resolver runs ignore
  `/etc/portage`, `/var/db/pkg` and the host's `make.conf`. Only the
  configured repository trees, the overlay's profiles and their
  `package.*` files are inputs, so the same command produces the same
  result on any machine. `repos.conf` is used only to locate repository
  trees. One host dependency is inherent to portage: when emerge runs
  with `ROOT != "/"` (the sandbox case), `create_trees()` always adds a
  settings instance for the host's running root, built from the host's
  `/etc/portage`, and resolves build-time dependencies against it
  (`--with-bdeps=y` keeps them in the merge list). The resolver can
  therefore emit host-flavoured findings - keyword hints carrying the
  host arch (e.g. `~amd64` on an arm64 profile) or "no ebuilds built
  with USE flags" for flags the host profile leaves off but the leaf
  enables (e.g. libdrm `video_cards_intel`). The script recognises
  these as `artifact` lines when the leaf's own state accepts the
  version/flag (`filter_host_artifact_hints`); an abort caused only by
  artifacts reports OK with a note. Anything portage reports beyond
  that reflects gaps in the overlay profiles themselves.
- Version/keyword data comes from each repository's
  `metadata/md5-cache/`, falling back to the ebuild files themselves
  (KEYWORDS/IUSE parsed from the ebuild body when the cache is missing
  or silent).
- Resolvability is checked with a real `emerge -pv` per leaf profile in
  a clean sandbox under `/tmp/opencode/overlay-maintenance/sandbox`,
  with an empty user config root and a minimal `make.conf` (sandbox
  lock/depcache paths, isolated `ROOT`, `VIDEO_CARDS`,
  `ACCEPT_LICENSE`, binary packages disabled). The missing
  keywords/masks reported by portage therefore reflect gaps in the
  overlay profiles themselves, apart from the running-root artifacts
  described under "Machine independence".

## Version rules (package.accept_keywords)

Applied per file arch (`devices/<arch>` files are arch-specific; other
files take the arch of the leaves that use them).

-0. Overlay packages: any package that has an ebuild in the maintained
   overlay itself is testing by convention; its entry is a versionless
   `cat/pkg ~<arch>` (no `=cat/pkg-ver` pin), and the version rules
   below do not apply to it. Live packages (`9999*`) have `KEYWORDS=""`
   and get `cat/pkg **`. Exception: packages from the switch overlay
   (different project, no testing convention) keep version pins - they
   only appear in the deferred switch profiles.
0. Masked versions are not candidates: any version masked by the main
   repository's global `profiles/package.mask` is excluded from version
   planning, `_follow_amd64`, floors and ADD selection. Example:
   `>=app-text/calibre-8.11.0` makes 8.15.0 unusable even though it has
   `~arm64`.
1. No downgrades: the planned version is never below the entry's own
   pin; new entries (ADD) additionally take the version the resolver
   selected as a floor.
2. A stable version exists for the arch: the newest stable. If the
   floor is newer than that, keep the floor (small downgrade until
   stable catches up). If the floor is at or below the newest stable,
   the entry is removed.
3. The newest version is testing for the arch: the newest version.
4. No keyword for the arch: follow the amd64 keywords (newest
   amd64-stable, else newest `~amd64`).
5. Nothing else matches: newest `~arch` version, else the newest
   released version (9999* live ebuilds are avoided when a released
   version exists).
6. The package is in no visible repository: report as UNKNOWN and do
   not change it (it may live in an overlay not synced on this
   machine; see `PROFILES.md` for switch).

The entry keyword is the narrowest token that accepts the target
version for the file arch: `~arch` (testing for arch), `*` (any stable
keyword), `~*` (any testing keyword), `**` (anything, including
unkeyworded versions). Note (verified against portage's
KeywordsManager): a keyword token matches the version's KEYWORDS
directly, not the profile arch - `*`/`~*` accept any arch's
stable/testing keyword and an explicit token like `~amd64` accepts the
version on every arch (visible for selection where the ebuild keyword
itself is visible). An entry without a keyword defaults to `~<arch>`
of the profile.

New entries (ADD) are grouped by (package, version, keyword) and placed
in the deepest profile dir shared by all leaves that need the group,
preferring a dir where the entry is effective for exactly those leaves
(every keyword entry that is read is effective, so "effective" means
the leaves whose chain contains the dir). If no dir matches exactly, the dir with the
fewest extra effective users wins (deepest on ties); deferred dirs are
never used as placement. A single-leaf need therefore usually lands in
that leaf's own dir (e.g. a pin only the rpi4 buildhost needs goes to
`my_rpi4_desktop_buildhost/`, not to `devices/rpi4`, where the plain
rpi4 world would pick it up too).

## Workflow

1. Report (read-only, nothing is written):
   `python3 skills/overlay-maintenance/tasks/profile-maintenance/scripts/maintain_profiles.py`
   Output sections:
   1. `package.accept_keywords` inventory with tree state
      (stable/testing/amd64/overall)
   2. `my-world-meta` resolvability per leaf profile (`my_switch_stage`
      is probed with `@system`, see `CHECK_ATOMS`; OK / BROKEN with
      the missing mask/keyword changes, required USE changes, not
      selected packages or dependency conflicts; an unexplained
      emerge abort shows its stderr tail, and findings that are only
      artifacts of the host's running-root settings are listed as
      `artifact`)
   3. planned `package.accept_keywords` changes per file
      (REMOVE / UPDATE / ADD / UNKNOWN, each with a reason)
   4. `package.use`/`package.use.force`/`package.use.mask` flag checks
      (stale flags; redundant vs. needed per leaf context)
   5. `package.mask` state (active / matches no version)

   Options: `--no-resolve` skips the (slow) resolver runs,
   `--profiles A,B` restricts to leaf profiles, `--sandbox PATH` chooses
   the sandbox directory (default `/tmp/opencode/overlay-maintenance/sandbox`),
   `--overlay PATH` points
   at another checkout, `--extra-repo NAME=PATH` (repeatable) adds a
   local overlay that is not in the host's repos.conf - required for
   the switch overlay (see `PROFILES.md`), without it the
   `my_switch_*` profiles are unresolvable and their packages are
   UNKNOWN. `--video-cards` sets `VIDEO_CARDS` in the clean sandbox
   `make.conf` (default `i915 intel radeon radeonsi amdgpu`; Nvidia/nouveau is
   deliberately avoided; '' leaves Gentoo's profile default untouched).
   Profile `make.defaults` (e.g. `devices/bben_mn9`, `devices/rpi4`)
   still overrides it. `--accept-license` sets `ACCEPT_LICENSE` in the
   sandbox `make.conf` (default `*`): accepting licenses is a machine
   decision, not an overlay task. The sandbox also disables binary
   packages (`-getbinpkg -usepkg`, empty `PORTAGE_BINHOST`) so old
   binhost contents never contaminate resolution, and it filters
   `use.force`/`use.mask` and `package.use.force`/`package.use.mask`
   flags from the reported USE changes (Portage already applies them
   during dependency calculation); the `package.use` flag report also
   evaluates the full profile USE state including these files.
2. Review the plan with the user. Report UNKNOWN entries, deferred
   profiles (`PROFILES.md`) and the USE/mask findings for manual
   decisions; do not act on them silently.
3. Apply only on explicit request:
   `python3 skills/overlay-maintenance/tasks/profile-maintenance/scripts/maintain_profiles.py --apply`
   Always run `--apply` without `--profiles`: the plan (and with it the
   ADD placement) depends on the set of leaves resolved, and a subset
   run places entries as if the missing leaves did not exist (a later
   full run then sees redundant duplicates).
   This rewrites the planned `package.accept_keywords` files in place,
   in up to 3 rounds (between rounds the resolvers re-run and the plan
   is recomputed, until nothing further is planned). New entries are
   per the ADD placement rule above (deepest shared dir, e.g.
   `devices/arm64` for needs shared by the rpi4 and switch profiles,
   `targets/desktop/...` for needs of the amd64 desktops); they are
   grouped under a `# entries maintained by
   skills/overlay-maintenance` comment. The resolvers then re-run
   against the updated overlay and the result is printed as section 7.
4. After applying: report the section 7 verification to the user. Run
   the overlay's verification (`pkgdev manifest`, see `AGENTS.md`) before any
   commit. Commit only when the user asks,
   and stage only the files of this task (the working tree may contain
   unrelated user WIP).

## Constraints

- Never apply changes silently: report first, `--apply` only on
  explicit user request.
- `--apply` writes `package.accept_keywords` only; package.use/mask
  changes stay report-only (decide those by hand).
- Do not edit `package.*` files of deferred profiles (`PROFILES.md`);
  report their state instead.
- Do not commit, tag, or push unless asked.
- If a needed tool is missing, name it with its check command; do not
  install it.
