#!/usr/bin/env python3
"""Shared helpers for overlay-maintenance scripts.

Provides:
- repository discovery from /etc/portage/repos.conf
- a read-only index over all ebuild repositories (versions, keywords, IUSE,
  ebuild default USE)
- overlay profile discovery and resolution (via the portage Python API)
- parsers for package.* profile files
- the version planning rules for package.accept_keywords entries
- a sandboxed `emerge` resolver to test the installability of a package set
  for a given overlay profile
"""

import configparser
import glob
import os
import re
import shutil
import subprocess
import sys

# ---------------------------------------------------------------------------
# repositories
# ---------------------------------------------------------------------------


def load_repos(etc="/etc/portage"):
    """Return ({repo_name: location}, main_repo_name)."""
    repos = {}
    main = None
    confd = os.path.join(etc, "repos.conf")
    if os.path.isfile(confd):
        files = [confd]
    elif os.path.isdir(confd):
        files = sorted(glob.glob(os.path.join(confd, "*.conf")))
    else:
        files = []
    for path in files:
        cp = configparser.ConfigParser()
        cp.read(path)
        for section in cp.sections():
            loc = cp.get(section, "location", fallback=None)
            if loc:
                repos[section] = loc
        main = cp.get("DEFAULT", "main-repo", fallback=main)
    if main is None:
        main = "gentoo" if "gentoo" in repos else (sorted(repos) or [None])[0]
    return repos, main


# ---------------------------------------------------------------------------
# version comparison (portage's vercmp)
# ---------------------------------------------------------------------------

_vercmp = None


def vercmp(a, b):
    """Compare two Gentoo versions. Returns -1, 0 or 1."""
    if a is None or b is None or a == b:
        return 0
    global _vercmp
    if _vercmp is None:
        from portage.versions import vercmp as _vc

        _vercmp = _vc
    r = _vercmp(str(a), str(b))
    if r is None:
        # uncomparable versions: fall back to string comparison
        return -1 if str(a) < str(b) else 1
    return r


# ---------------------------------------------------------------------------
# tree index
# ---------------------------------------------------------------------------


class Version:
    """One ebuild version of a CP in one repository."""

    __slots__ = (
        "cp",
        "cpv",
        "cat",
        "pkg",
        "ver",
        "repo",
        "keywords",
        "iuse",
        "iuse_signed",
        "iuse_plus",
        "use_default",
        "ebuild",
        "masked",
    )

    def __init__(self, cp, ver, repo, ebuild=""):
        self.masked = False
        self.cp = cp
        self.cat, self.pkg = cp.split("/")
        self.ver = ver
        self.repo = repo
        self.cpv = f"{cp}-{ver}"
        self.ebuild = ebuild
        self.keywords = set()
        self.iuse = set()  # flag names without sign
        self.iuse_signed = set()  # raw IUSE tokens, signs preserved
        self.iuse_plus = set()  # names of flags default-on via '+'
        self.use_default = set()  # flags on by default in this ebuild

    def keyword_status(self, arch):
        """'stable', 'testing' or None for a given arch."""
        if arch in self.keywords:
            return "stable"
        if "~" + arch in self.keywords:
            return "testing"
        return None

    def __repr__(self):
        return f"<{self.cpv}::{self.repo} {sorted(self.keywords)}>"


def version_constraint_matches(version_raw, ver):
    """Does a version-part (with operator, as in a mask atom) match ver?"""
    if version_raw is None:
        return True
    for op in ("~=", ">=", "<=", "~", "^", "=", ">", "<"):
        if version_raw.startswith(op):
            target = version_raw[len(op) :].split(":", 1)[0]
            if not target:
                return True
            # '*' suffix is a glob on the version string (e.g. =foo-1.2*)
            glob_ver = None
            if target.endswith("*"):
                glob_ver = target[:-1]
                target = target[:-1]
            r = vercmp(ver, target)
            if op in ("~", "^"):
                return ver.startswith(target)
            if glob_ver is not None:
                return (
                    (r >= 0 if op in ("=", "~=") else r > 0)
                    and ver.startswith(glob_ver)
                )
            if op == "=":
                return r == 0
            if op == "~=":
                return r >= 0
            if op == ">":
                return r > 0
            if op == ">=":
                return r >= 0
            if op == "<":
                return r < 0
            if op == "<=":
                return r <= 0
    return True


def atom_matches_version(atom, v):
    """Does a package.mask atom (unversioned, =, >=, ..., :slot, ::repo) match v?"""
    atom = atom.strip()
    if not atom or atom.startswith(("*", "#")) or "-" not in atom:
        return False
    # strip repo/slot/use qualifiers before the version part
    atom = atom.split("::", 1)[0].split("[", 1)[0]
    cp, ver_raw = split_atom(atom)
    if cp != v.cp:
        return False
    if ver_raw is None:
        return True  # unversioned mask atom masks the whole package
    if ":" in ver_raw:
        slot = ver_raw.split(":", 1)[1]
        if slot and slot != "0":
            return False
        ver_raw = ver_raw.split(":", 1)[0]
    ver_part = ver_raw.lstrip("~=<>^")
    if not ver_part:
        return True
    for op in ("~=", ">=", "<=", "~", "^", "=", ">", "<"):
        if ver_raw.startswith(op):
            return version_constraint_matches(ver_raw, v.ver)
    # bare version means exact match
    return version_constraint_matches("=" + ver_part, v.ver)


def load_profile_masks(repos, main_repo):
    """Global package.mask atoms of the main repository's profiles."""
    loc = repos.get(main_repo)
    if not loc:
        return []
    mask_file = os.path.join(loc, "profiles", "package.mask")
    if not os.path.isfile(mask_file):
        return []
    out = []
    with open(mask_file) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            out.append(line.split()[0])
    return out


class TreeIndex:
    """Lazy read-only index of all repositories' ebuild versions."""

    def __init__(self, repos, main_repo="gentoo"):
        self.repos = repos
        self.main_repo = main_repo
        self._cache = {}
        self.profile_masks = load_profile_masks(repos, main_repo)

    def versions(self, cp):
        """All versions of CP across all repositories.

        Layout: <repo>/<cat>/<pkg>/<pkg>-<ver>.ebuild
        """
        if cp in self._cache:
            return self._cache[cp]
        cat, pkg = cp.split("/")
        out = []
        ebuild_re = re.compile(rf"^{re.escape(pkg)}-(?P<ver>.+)\.ebuild$")
        for repo, loc in sorted(self.repos.items()):
            pkgdir = os.path.join(loc, cat, pkg)
            if not os.path.isdir(pkgdir):
                continue
            for name in os.listdir(pkgdir):
                m = ebuild_re.match(name)
                if not m:
                    continue
                v = Version(cp, m.group("ver"), repo, os.path.join(pkgdir, name))
                self._fill_from_cache(v, loc)
                self._fill_from_ebuild(v)
                # versions masked by the main repo's global profile mask
                # are never valid candidates for an accept_keywords entry
                if repo == self.main_repo:
                    v.masked = any(
                        atom_matches_version(atom, v) for atom in self.profile_masks
                    )
                out.append(v)
        out.sort(key=lambda v: (v.repo, v.ver))
        self._cache[cp] = out
        return out

    def _fill_from_cache(self, v, repo_loc):
        cache = os.path.join(
            repo_loc, "metadata", "md5-cache", v.cat, f"{v.pkg}-{v.ver}"
        )
        if not os.path.isfile(cache):
            return
        keywords = None
        iuse = None
        with open(cache) as f:
            for line in f:
                if line.startswith("KEYWORDS="):
                    keywords = line.split("=", 1)[1].split()
                elif line.startswith("IUSE="):
                    iuse = line.split("=", 1)[1].split()
                if keywords is not None and iuse is not None:
                    break
        if keywords is not None:
            v.keywords = set(keywords)
        if iuse is not None:
            self._set_iuse(v, iuse)

    def _fill_from_ebuild(self, v):
        if not os.path.isfile(v.ebuild):
            return
        with open(v.ebuild) as f:
            text = f.read()
        if not v.keywords:
            v.keywords = self._keywords_from_ebuild(text, v.ver)
        if not v.iuse:
            iuse = self._var_from_ebuild(text, "IUSE")
            if iuse is not None:
                self._set_iuse(v, iuse.split())
        self._set_use_default(v)

    @staticmethod
    def _var_from_ebuild(text, var):
        """Top-level (unindented) assignment of var, quoted or not.

        Handles multi-line quoted values (IUSE=\"...\\n...\"). Returns the
        value without quotes, or None.
        """
        m = re.search(rf'(?m)^{var}="\s*(?P<val>.*?)\s*"', text, re.S)
        if m:
            return m.group("val")
        m = re.search(rf"(?m)^{var}=(?P<val>[^\n]*)", text)
        if m:
            return m.group("val").strip().strip('"')
        return None

    @staticmethod
    def _keywords_from_ebuild(text, ver):
        """Approximate KEYWORDS from an ebuild file (best effort).

        A top-level KEYWORDS= assignment wins. Conditional (indented)
        assignments are handled for the common live-ebuild patterns
        (``if [[ ${PV} == 9999 ]]`` / ``case ${PV} in``): the keyworded
        non-live branch does not apply to 9999, so live ebuilds are
        treated as unkeyworded unless a top-level assignment says
        otherwise. For non-live versions the last non-empty indented
        value is used.
        """
        top = TreeIndex._var_from_ebuild(text, "KEYWORDS")
        if top is not None:
            return set(top.split())
        indented = []
        for line in text.splitlines():
            s = line.lstrip()
            if s.startswith("KEYWORDS="):
                indented.append(s.split("=", 1)[1].strip().strip('"'))
        if ver.startswith("9999"):
            return set()
        nonempty = [val for val in indented if val]
        if nonempty:
            return set(nonempty[-1].split())
        return set()

    @staticmethod
    def _set_iuse(v, iuse_tokens):
        v.iuse_signed = {t for t in iuse_tokens if t}
        v.iuse = {t.lstrip("+-") for t in iuse_tokens if t}
        v.iuse_plus = {t.lstrip("+") for t in iuse_tokens if t.startswith("+")}

    def _set_use_default(self, v):
        """Flags that are on by default in this ebuild."""
        on = set(v.iuse_plus)
        if not os.path.isfile(v.ebuild):
            v.use_default = frozenset(on)
            return
        with open(v.ebuild) as f:
            text = f.read()
        m = re.search(r'(?m)^USE\s*=\s*"([^"]*)"', text)
        if m:
            body = m.group(1)
            has_iuse_uses = "${IUSE_USES}" in body
            for tok in body.split():
                if tok.startswith("$"):
                    continue
                if tok.startswith("-") and len(tok) > 1:
                    on.discard(tok[1:])
                else:
                    on.add(tok)
            if has_iuse_uses:
                # ${IUSE_USES} expands with the IUSE signs: plain and +
                # flags are on, - flags are off.
                for flag in v.iuse_signed:
                    if flag.startswith("-"):
                        on.discard(flag[1:])
                    else:
                        on.add(flag.lstrip("+"))
        v.use_default = frozenset(on)

    # -- keyword buckets -------------------------------------------------

    def best(self, cp, arch):
        """Highest version in each keyword bucket.

        Returns a dict with keys:
          stable   - highest version stable for arch (or None)
          testing  - highest version ~arch (or None)
          amd64    - highest version with an amd64 keyword (or None)
          overall  - highest version of any keyword state (or None)
        """
        result = {"stable": None, "testing": None, "amd64": None, "overall": None}
        for v in self.versions(cp):
            if v.masked:
                continue
            if v.keyword_status(arch) == "stable" and (
                result["stable"] is None or vercmp(v.ver, result["stable"].ver) > 0
            ):
                result["stable"] = v
            if v.keyword_status(arch) == "testing" and (
                result["testing"] is None or vercmp(v.ver, result["testing"].ver) > 0
            ):
                result["testing"] = v
            if ("amd64" in v.keywords or "~amd64" in v.keywords) and (
                result["amd64"] is None or vercmp(v.ver, result["amd64"].ver) > 0
            ):
                result["amd64"] = v
            if result["overall"] is None or vercmp(v.ver, result["overall"].ver) > 0:
                result["overall"] = v
        return result


# ---------------------------------------------------------------------------
# package.* file parsing
# ---------------------------------------------------------------------------


def split_atom(atom):
    """Split a portage atom into (cp, version-part-or-None).

    The version part keeps its operator, e.g. '=cat/pkg-1.0' -> ('=1.0').
    Slot and repository suffixes are dropped.

    Package names may contain dashes, so the version starts at the last
    dash that is followed by a digit (Gentoo versions always start with
    a digit).
    """
    a = atom.split("::", 1)[0]
    m = re.match(
        r"^(?P<op>[~^=<>!]*)(?P<head>[A-Za-z0-9+][\w+.-]*/[\w+.-]+?)(?::(?P<slot>[^:/]+(/[^:/]+)?))?$",
        a,
    )
    if not m:
        return None, None
    head = m.group("head")
    op = m.group("op")
    version = None
    for i in range(len(head) - 2, -1, -1):
        if head[i] == "-" and head[i + 1].isdigit():
            version = op + head[i + 1 :]
            head = head[:i]
            break
    return head, version


def atom_version(version):
    """Extract the plain version string from a version-part like '=1.0:0/1'."""
    if version is None:
        return None
    v = version.lstrip("~^=<>!")
    v = v.split(":", 1)[0]
    return v or None


def parse_package_line(line):
    """Parse one non-comment line of a package.* file.

    Returns (atom, [rest...]) or None.
    """
    line = line.strip()
    if not line or line.startswith("#"):
        return None
    parts = line.split()
    return parts[0], parts[1:]


def parse_profile_files(overlay_root):
    """All package.* files in the overlay, grouped by profile directory.

    Returns {profile_relpath: {file_basename: [raw lines]}}.
    """
    profiles_dir = os.path.join(overlay_root, "profiles")
    result = {}
    for dirpath, _dirnames, filenames in os.walk(profiles_dir):
        for name in filenames:
            if name.startswith("package."):
                rel = os.path.relpath(dirpath, profiles_dir)
                result.setdefault(rel, {})[name] = []
                with open(os.path.join(dirpath, name)) as f:
                    result[rel][name] = [
                        ln.rstrip("\n") for ln in f
                    ]
    return result


# ---------------------------------------------------------------------------
# overlay profiles
# ---------------------------------------------------------------------------


_ARCH_BY_MACHINE = {
    "x86_64": "amd64",
    "i686": "x86",
    "i386": "x86",
    "aarch64": "arm64",
    "armv7l": "arm",
    "armv8l": "arm64",
    "ppc64le": "ppc64",
    "riscv64": "riscv",
}


def host_arch():
    """Portage arch name of the machine running the script."""
    import platform

    machine = platform.machine()
    return _ARCH_BY_MACHINE.get(machine, machine.lower())


def repo_name(overlay_root):
    path = os.path.join(overlay_root, "profiles", "repo_name")
    if os.path.isfile(path):
        with open(path) as f:
            return f.read().strip()
    return os.path.basename(os.path.normpath(overlay_root))


def discover_profiles(overlay_root):
    """All profile directories (part of a parent chain: make.defaults,
    parent or package.* files - e.g. devices/arm64 only carries
    package.* files)."""
    profiles_dir = os.path.join(overlay_root, "profiles")
    out = {}
    for dirpath, _dirnames, filenames in os.walk(profiles_dir):
        if "make.defaults" in filenames or "parent" in filenames:
            out[os.path.relpath(dirpath, profiles_dir)] = dirpath
        elif any(f.startswith("package.") for f in filenames):
            out[os.path.relpath(dirpath, profiles_dir)] = dirpath
    return out


def read_parents(profile_dir):
    """Parent entries: [(repo_or_None, profile_path), ...]."""
    out = []
    pf = os.path.join(profile_dir, "parent")
    if not os.path.isfile(pf):
        return out
    with open(pf) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" in line:
                r, p = line.split(":", 1)
                out.append((r, p.strip("/")))
            else:
                out.append((None, line))
    return out


def referenced_profiles(overlay_root):
    """Set of profile relpaths that are referenced as a parent by another."""
    name = repo_name(overlay_root)
    profiles = discover_profiles(overlay_root)
    referenced = set()
    for rel, d in profiles.items():
        for r, p in read_parents(d):
            if r == name:
                referenced.add(p)
            elif r is None:
                # relative to the profile's own directory
                target = os.path.normpath(os.path.join(d, p))
                for rel2, d2 in profiles.items():
                    if d2 == target:
                        referenced.add(rel2)
    return referenced


def leaf_profiles(overlay_root):
    """Profiles that have a parent file and are not referenced by others."""
    profiles = discover_profiles(overlay_root)
    referenced = referenced_profiles(overlay_root)
    return sorted(
        rel
        for rel, d in profiles.items()
        if os.path.isfile(os.path.join(d, "parent")) and rel not in referenced
    )


def _append_profile_vars(env, make_defaults):
    """Apply the quoted assignments of a make.defaults file to env.

    Portage semantics: each assignment replaces the variable with the
    fully expanded value, so USE="$USE -foo" appends to the previous USE
    exactly once.
    """
    with open(make_defaults) as f:
        text = f.read()
    for var, val in re.findall(
        r'(?m)^\s*([A-Z][A-Z0-9_]*)\s*=\s*"([^"]*)"', text
    ):
        env[var] = re.sub(
            r"\$\{?([A-Z][A-Z0-9_]*)\}?",
            lambda m: env.get(m.group(1), ""),
            val,
        ).strip()


def resolve_profile(profile_dir, repos=None):
    """Resolve a profile's parent chain and make.defaults, ignoring host config.

    Returns {'ok': bool, 'chain': [dirs], 'arch': str|None,
    'use': str, 'video_cards': str, 'error': str|None}
    """
    if repos is None:
        repos, _main = load_repos()
    try:
        chain = []
        visited = set()

        def visit(d):
            d = os.path.normpath(d)
            if d in visited:
                return
            visited.add(d)
            # parents first, so their make.defaults are applied before the
            # child's (portage chain order: root ... leaf)
            for repo, path in read_parents(d):
                if repo is None:
                    visit(os.path.join(d, path))
                elif repo in repos:
                    visit(os.path.join(repos[repo], "profiles", path))
                else:
                    raise FileNotFoundError(f"{repo}:{path}")
            chain.append(d)

        visit(os.path.abspath(profile_dir))
        env = {}
        for d in chain:
            md = os.path.join(d, "make.defaults")
            if os.path.isfile(md):
                _append_profile_vars(env, md)
        return {
            "ok": True,
            "chain": chain,
            "arch": env.get("ARCH"),
            "use": env.get("USE", ""),
            "video_cards": env.get("VIDEO_CARDS", ""),
            "error": None,
        }
    except Exception as e:  # noqa: BLE001 - report any resolution failure
        return {
            "ok": False,
            "chain": [],
            "arch": None,
            "use": "",
            "video_cards": "",
            "error": f"parent profile not found or unresolvable: {e}",
        }


def profile_use_state(profile_dir, repos=None):
    """Evaluate use.force/use.mask and package.use.force/mask along a chain.

    Portage processes profiles in chain order (root first, leaf last); later
    entries override earlier ones. Returns:
      {'use': set(global USE flags after global force/mask),
       'force': {cp_or_None: set(flags)},
       'mask': {cp_or_None: set(flags)}}
    A None key denotes global (non-package-specific) flags.
    """
    resolved = resolve_profile(profile_dir, repos=repos)
    force = {}
    mask = {}
    for pdir in resolved.get("chain", []):
        for name, table in (
            ("use.force", force),
            ("use.mask", mask),
            ("package.use.force", force),
            ("package.use.mask", mask),
        ):
            path = os.path.join(pdir, name)
            if not os.path.isfile(path):
                continue
            pkg_specific = name.startswith("package.")
            with open(path) as f:
                for parsed in (parse_package_line(ln) for ln in f):
                    if parsed is None:
                        continue
                    atom, flags = parsed
                    if pkg_specific:
                        cp, _ver = split_atom(atom)
                        if cp is None:
                            continue
                    else:
                        cp = None
                        flags = atom.split()
                    bucket = table.setdefault(cp, set())
                    for fl in flags:
                        if fl.startswith("-"):
                            bucket.discard(fl[1:])
                        else:
                            bucket.add(fl)
    use = set(resolved.get("use", "").split())
    for fl in force.get(None, set()):
        use.add(fl)
    for fl in mask.get(None, set()):
        use.discard(fl)
    return {"use": use, "force": force, "mask": mask}


# Gentoo archs (stable knowledge); device profile dirs may be named
# after an arch (devices/amd64) or after a device (devices/rpi4)
KNOWN_ARCHES = {
    "alpha",
    "amd64",
    "arm",
    "arm64",
    "hppa",
    "loong",
    "m68k",
    "mips",
    "ppc",
    "ppc64",
    "ppc64el",
    "riscv",
    "s390",
    "sparc",
    "x86",
    "x86-fbsd",
}


def chain_profile_dirs(resolved_chain, overlay_root):
    """Overlay profile dirs that are part of a resolved chain (leaf last)."""
    profiles = discover_profiles(overlay_root)
    out = []
    for d in resolved_chain:
        for rel, pd in profiles.items():
            if pd == os.path.normpath(d):
                out.append((rel, pd))
    return out


def chain_puse(chain_dirs, exclude_file=None):
    """Profile package.use flags per CP, in chain order (root first).

    Returns {cp: [( [flags], source_file ), ...]}
    """
    out = {}
    for d in chain_dirs:
        f = os.path.join(d, "package.use")
        if f == exclude_file or not os.path.isfile(f):
            continue
        with open(f) as fh:
            for line in fh:
                parsed = parse_package_line(line)
                if parsed is None:
                    continue
                atom, flags = parsed
                cp, _ver = split_atom(atom)
                if cp is None:
                    continue
                out.setdefault(cp, []).append((flags, f))
    return out


# ---------------------------------------------------------------------------
# version planning rules
# ---------------------------------------------------------------------------


def _follow_amd64(index, cp):
    """Newest unmasked version keyworded for amd64 (stable preferred)."""
    stable_a = None
    testing_a = None
    for v in index.versions(cp):
        if v.masked:
            continue
        st = v.keyword_status("amd64")
        if st == "stable" and (stable_a is None or vercmp(v.ver, stable_a.ver) > 0):
            stable_a = v
        elif st == "testing" and (
            testing_a is None or vercmp(v.ver, testing_a.ver) > 0
        ):
            testing_a = v
    return stable_a or testing_a


def _newest_released(index, cp):
    """Newest unmasked version that is not a live (9999*) ebuild, or None."""
    best = None
    for v in index.versions(cp):
        if v.masked or v.ver.startswith("9999"):
            continue
        if best is None or vercmp(v.ver, best.ver) > 0:
            best = v
    return best


def plan_version(index, cp, arch, floor_ver=None):
    """Plan the version to unmask for CP in an arch.

    Rules (in order):
    - never consider versions masked by the main repo's profile mask
    - no downgrades: the result is never below floor_ver (when it is unmasked
      and in the tree)
    - a stable exists: the newest stable (a small downgrade until stable
      catches up); if the floor is newer, keep the floor
    - the newest version is testing for the arch: the newest version
    - no keyword for the arch: follow the amd64 keywords (newest
      amd64-stable, else newest ~amd64)
    - fallback: newest ~arch version, else the newest released version
    - the result is stable for the arch: no entry needed

    Returns (target_version, entry_keyword_or_None, reason, known).
    known=False when the package is not in any visible repository (the
    entry then needs manual review, e.g. it may live in an overlay that is
    only present on other machines).
    """
    best = index.best(cp, arch)
    stable, testing, overall = best["stable"], best["testing"], best["overall"]
    if overall is None:
        return (
            None,
            None,
            "package not in any visible repository (check manually)",
            False,
        )

    # resolve the floor against the tree (a masked floor cannot be kept)
    floor = None
    if floor_ver is not None:
        floor = next(
            (v for v in index.versions(cp) if v.ver == floor_ver and not v.masked),
            None,
        )

    if stable is not None:
        if floor is not None and vercmp(floor.ver, stable.ver) > 0:
            # pinned version is newer than the newest stable:
            # keep it (no downgrade) until stable catches up
            return (
                floor.ver,
                kw_for(floor, arch),
                f"newest stable is {stable.ver}, keeping {floor.ver} "
                f"until stable catches up",
                True,
            )
        return (
            stable.ver,
            None,
            f"stable {stable.ver} available, entry not needed",
            True,
        )

    # no stable version for this arch
    reason_extra = ""
    if overall.keyword_status(arch) == "testing":
        # the newest version is testing for this arch
        target = overall
    else:
        # the newest version is not keyworded for this arch
        follow = _follow_amd64(index, cp)
        if follow is not None:
            target = follow
            reason_extra = f" (no {arch} keywords, following amd64)"
        elif testing is not None:
            target = testing
            reason_extra = f" (no {arch} keywords, using newest ~{arch})"
        else:
            # a live ebuild (9999) may live in another repository with a
            # different dependency tree; prefer the newest released version
            target = _newest_released(index, cp) or overall
            reason_extra = " (no keywords at all)"

    if floor is not None and vercmp(floor.ver, target.ver) > 0:
        target = floor
        reason_extra += f" (floor {floor.ver} kept, no downgrade)"

    kw = kw_for(target, arch)
    if kw is None:
        return (
            None,
            None,
            f"no usable version (stable={stable.ver if stable else '-'}"
            f" testing={testing.ver if testing else '-'})",
            True,
        )
    return target.ver, kw, f"newest usable is {target.ver}{reason_extra}", True


def kw_for(v, arch):
    """Narrowest accept_keywords token that accepts version v on arch.

    Returns None when no entry is needed (stable for arch). The token
    semantics follow portage's KeywordsManager:
      *    accepts a version that has any stable keyword
      ~*   accepts a version that has any testing keyword
      **   accepts anything, including unkeyworded versions
    """
    status = v.keyword_status(arch)
    if status == "stable":
        return None
    if status == "testing":
        return "~" + arch
    if any(not k.startswith("~") and not k.startswith("-") for k in v.keywords):
        return "*"
    if any(k.startswith("~") for k in v.keywords):
        return "~*"
    return "**"


# ---------------------------------------------------------------------------
# sandboxed emerge resolver
# ---------------------------------------------------------------------------


class ResolverSandbox:
    """Run `emerge -pv` for a given overlay profile in an isolated root."""

    def __init__(
        self, base_dir, repos=None, main_repo="gentoo", video_cards=None,
        accept_license="*",
    ):
        self.base = base_dir
        self.repos = repos
        self.main_repo = main_repo
        self.video_cards = video_cards
        self.accept_license = accept_license
        self.root = os.path.join(base_dir, "root")
        self.etc_root = os.path.join(base_dir, "etc")
        self.repo_copy = os.path.join(base_dir, "overlay-repo")
        self.name = None  # overlay repository name, set on prepare()
        self.forced_use = {}  # cp -> set(forced flags), from profile chain
        self.masked_use = {}  # cp -> set(masked flags), from profile chain
        self.global_use = set()  # global USE flags of the resolved profile

    def prepare(self, overlay_root, profile_rel, repo_name_=None):
        """Set up a clean, machine-independent sandbox for one leaf profile.

        No /etc/portage settings, user-local package.* files or machine
        make.conf are copied: the sandboxed emerge sees only the
        repository trees and the overlay profiles. One host dependency
        is inherent to portage: for ROOT != "/" create_trees() always
        adds a settings instance for the host's running root ("/"),
        built from the host /etc/portage with a stripped environment.
        On foreign-arch leaf profiles the resolver can therefore emit
        keyword hints carrying the host arch (e.g. ~amd64 on arm64);
        the profile-maintenance script filters those (see TASK.md).
        """
        import portage.repository.config  # noqa: F401 - ensure portage works

        self.name = repo_name_ or repo_name(overlay_root)
        shutil.rmtree(self.base, ignore_errors=True)
        os.makedirs(os.path.join(self.etc_root, "portage"))
        os.makedirs(self.root)

        with open(os.path.join(self.etc_root, "portage", "make.conf"), "w") as f:
            f.write(f"PORTAGE_LOCK_DIR=\"{self.base}/lock\"\n")
            f.write(f"PORTAGE_DEPCACHEDIR=\"{self.base}/depcache\"\n")
            if self.video_cards is not None:
                # Profile make.defaults (e.g. devices/bben_mn9, devices/rpi4)
                # overrides make.conf, so device-specific VIDEO_CARDS still win.
                f.write(f"VIDEO_CARDS=\"{self.video_cards}\"\n")
            if self.accept_license:
                # Accepting licenses is a machine decision, not an overlay one.
                f.write(f"ACCEPT_LICENSE=\"{self.accept_license}\"\n")
            # Keep the installed-package database isolated from the host:
            # without ROOT, portage reads the host's /var/db/pkg even when
            # --root is passed, which leaks installed versions/USE flags
            # into the clean resolver check.
            f.write(f"ROOT=\"{self.root}/\"\n")
            # Old binhost contents are not part of overlay maintenance:
            # resolve strictly against the repository trees.
            f.write("PORTAGE_BINHOST=\"\"\n")
            f.write("FEATURES=\"-getbinpkg -usepkg\"\n")

        # copy the overlay repository, then point the profile at the copy
        shutil.copytree(
            overlay_root, self.repo_copy, ignore=shutil.ignore_patterns(".git")
        )
        profile_target = os.path.join(self.repo_copy, "profiles", profile_rel)
        os.symlink(profile_target, os.path.join(self.etc_root, "portage", "make.profile"))

        # repos.conf generated from the passed-in repo map, with the
        # overlay location pointing at the sandbox copy
        repos = dict(self.repos or load_repos()[0])
        lines = [f"[DEFAULT]\nmain-repo = {self.main_repo}\n"]
        for name, loc in sorted(repos.items()):
            if os.path.normpath(loc) == os.path.normpath(overlay_root):
                loc = self.repo_copy
            lines.append(f"[{name}]\nlocation = {loc}\n")
        with open(os.path.join(self.etc_root, "portage", "repos.conf"), "w") as f:
            f.write("\n".join(lines))
        state = profile_use_state(profile_target, repos=self.repos)
        self.global_use = state["use"]
        # USE_EXPAND: emerge enables <var>_<token> flags from the
        # VIDEO_CARDS variable (sandbox make.conf unless the profile
        # chain sets its own); include them in the profile state so
        # forced-by-profile flags are recognized.
        vc = resolve_profile(profile_target, repos=self.repos).get("video_cards")
        if not vc:
            vc = self.video_cards or ""
        # '-*' only resets tokens inherited from other layers; the
        # positive tokens are what emerge enables as video_cards_<tok>
        self.global_use |= {
            "video_cards_" + t.lstrip("-+") for t in vc.split() if not t.startswith("-")
        }
        self.forced_use = {
            cp: flags for cp, flags in state["force"].items() if cp is not None
        }
        self.masked_use = {
            cp: flags for cp, flags in state["mask"].items() if cp is not None
        }
        return self

    def set_profile_files(self, changes):
        """Apply planned package.* changes to the repository copy.

        changes: {profile_relpath: {file_basename: [lines]}}
        """
        for rel, files in changes.items():
            for fname, lines in files.items():
                path = os.path.join(self.repo_copy, "profiles", rel, fname)
                with open(path, "w") as f:
                    f.write("\n".join(lines) + "\n")

    def run(self, atoms=("app-misc/my-world-meta",)):
        """Run emerge -pv and parse the result.

        --with-bdeps=y keeps build-time dependencies in the merge list
        even though the sandbox root has nothing installed yet; without
        it the printed list would not be complete.
        """
        cmd = [
            "emerge",
            "--root",
            self.root,
            "--with-bdeps=y",
            "-pv",
            "--quiet-build=n",
        ]
        for a in atoms:
            cmd.append(a)
        env = dict(os.environ)
        # the config dir is <configroot>/etc/portage; ROOT must also point
        # into the sandbox so emerge does not read the host's /var/db/pkg
        env["PORTAGE_CONFIGROOT"] = self.base
        env["ROOT"] = self.root + "/"
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=env,
        )
        res = parse_emerge_output(proc.stdout, proc.stderr, proc.returncode)
        # Portage applies use.force/use.mask, package.use.force/mask and
        # global USE during dependency calculation, but reports forced or
        # masked flags in the autounmask USE block for packages that are
        # not installed in the clean sandbox. Those are already decided by
        # the profile - only report USE changes beyond that profile state.
        if res["use_lines"]:
            kept = []
            artifacts = res.setdefault("host_artifact_hints", [])
            for ln in res["use_lines"]:
                atom = ln.split()[0]
                cp, _ver = split_atom(atom)
                settled = set(self.global_use)
                for table in (self.forced_use, self.masked_use):
                    if None in table:
                        settled.update(table[None])
                    if cp and cp in table:
                        settled.update(table[cp])
                # emerge prints flags either space-separated or bracketed
                req = ln[len(atom) :].strip()
                if req.startswith("["):
                    req = req.strip("[]")
                req_flags = set(req.split())
                if req_flags and req_flags <= settled:
                    # the sandbox settings enable the flags already, so
                    # this change request comes from the host's
                    # running-root settings, not from the merge root
                    artifacts.append(ln + " (profile state enables the flag/s)")
                    continue
                kept.append(ln)
            res["use_lines"] = kept
        return res


_SELECTED_RE = re.compile(
    r"^\[(ebuild|binary)\s+\S+\s+\]\s+(?P<cpv>[^\s]+?)::(?P<repo>\S+)"
)


_NEEDED_CHANGES_RE = re.compile(
    r"^The following (?P<kind>.+?) changes are necessary to proceed:"
)


def parse_emerge_output(stdout, stderr, returncode):
    """Parse `emerge -pv` output.

    Returns a dict:
      exit: return code
      selected: [{cp, ver, repo, cpv}]
      unmask_lines: {kind: [lines]} - atom lines from the
        "mask/keyword changes are necessary" blocks (kind = "mask" or
        "keyword")
      use_lines: [lines] - from the "USE changes are necessary" block
      missing_use_deps: [lines] - "no ebuilds built with USE flags to
        satisfy" errors with their "Change USE" items and "could
        satisfy ... have been masked" headers
      not_selected: [{cp, slot}] (from "REQUIRED packages have not been selected")
      conflicts: [[lines]] - REQUIRED_USE "unmet requirements" blocks
      slot_conflicts: [cp:slot] - from slot conflict headers
      warnings: [lines]
      raw: (stdout, stderr)
    """
    selected = []
    for line in stdout.splitlines():
        m = _SELECTED_RE.match(line.strip())
        if m:
            cpv, repo = m.group("cpv"), m.group("repo")
            cp, ver = _split_cpv(cpv)
            selected.append({"cp": cp, "ver": ver, "repo": repo, "cpv": cpv})

    unmask_lines = {}
    use_lines = []
    missing_use_deps = []
    not_selected = []
    conflicts = []
    slot_conflicts = []
    lines = stderr.splitlines()
    mode = None  # None | ("unmask", kind) | "required"
    conflict = None  # current "unmet requirements" block (list of lines)
    use_error_open = False  # inside a "no ebuilds built with USE flags" block
    for i, line in enumerate(lines):
        stripped = line.strip()

        if "there are no ebuilds built with USE flags to satisfy" in stripped:
            # a USE-conditional dependency has no satisfying ebuild for
            # the settings this edge was resolved against
            mode = None
            conflict = None
            use_error_open = True
            missing_use_deps.append(stripped)
            continue
        if "could satisfy" in stripped and stripped.endswith("have been masked."):
            # an atom whose every candidate is masked (by keywords or
            # USE); keep it visible - the block alone cannot be proven
            # to be a running-root artifact
            mode = None
            conflict = None
            use_error_open = False
            missing_use_deps.append(stripped)
            continue
        if use_error_open:
            if stripped.startswith("!!! One of the following packages"):
                continue
            if stripped.startswith("- "):
                missing_use_deps.append(stripped)
                continue
            use_error_open = False

        if conflict is not None:
            if stripped.startswith("(dependency required by") or stripped.startswith("!!!"):
                conflicts.append(conflict)
                conflict = None
                continue
            if not stripped:
                continue
            if (
                line.startswith((" ", "\t"))
                or stripped.startswith("- ")
                or "REQUIRED_USE" in stripped
                or stripped.startswith("The following")
            ):
                conflict.append(stripped)
                continue
            conflicts.append(conflict)
            conflict = None

        if "has unmet requirements" in stripped:
            mode = None
            conflict = [stripped.lstrip("! ").strip()]
            continue
        if "Multiple package instances within a single package slot" in stripped:
            mode = None
            for j in range(i + 1, min(i + 6, len(lines))):
                m = re.match(
                    r"^(?P<cp>[A-Za-z0-9+][\w+.-]*/[\w+.-]+(?::\S+)?)\s+for\s+",
                    lines[j].strip(),
                )
                if m:
                    slot_conflicts.append(m.group("cp"))
                    break
            continue
        m = _NEEDED_CHANGES_RE.match(stripped)
        if m:
            kind = m.group("kind").lower()
            if kind in ("mask", "keyword"):
                mode = ("unmask", kind)
            elif kind == "use":
                mode = ("use",)
            else:
                mode = None
            continue
        if "REQUIRED packages have not been selected" in stripped:
            mode = "required"
            continue

        if mode == "required":
            m = re.match(r"^\*?\s*(\S+?)\s*\((.+?)\)\s*$", stripped)
            if m:
                not_selected.append({"cp": m.group(1), "slot": m.group(2)})
            elif not stripped:
                mode = None
        elif mode is not None and mode[0] == "unmask":
            if not stripped or stripped.startswith(("!!!", "NOTE", "For ")):
                mode = None
                continue
            cp, _ver = split_atom(stripped.split()[0])
            if cp is not None:
                unmask_lines.setdefault(mode[1], []).append(stripped)
        elif mode is not None and mode[0] == "use":
            if not stripped or stripped.startswith(("!!!", "NOTE", "For ")):
                mode = None
                continue
            if stripped.startswith(("#", "(", "*")):
                continue
            use_lines.append(stripped)

    if conflict is not None:
        conflicts.append(conflict)

    warnings = [
        ln.strip()
        for ln in lines
        if "have been skipped due to a dependency conflict" in ln
        or "no ebuilds to satisfy" in ln.lower()
    ]

    return {
        "exit": returncode,
        "selected": selected,
        "unmask_lines": unmask_lines,
        "use_lines": use_lines,
        "missing_use_deps": missing_use_deps,
        "not_selected": not_selected,
        "conflicts": conflicts,
        "slot_conflicts": slot_conflicts,
        "warnings": warnings,
        "raw": (stdout, stderr),
    }


def _split_cpv(cpv):
    """Split 'cat/pkg-ver[:slot]' into (cp, ver-without-slot)."""
    m = re.match(r"^(?P<cp>[A-Za-z0-9+][\w+.-]*/[\w+.-]+?)-(?P<ver>.+)$", cpv)
    if not m:
        return cpv, ""
    ver = m.group("ver").split(":", 1)[0]
    return m.group("cp"), ver
