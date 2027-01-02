#!/usr/bin/env python3
"""Maintain the package.* files of the bell07 overlay profile.

What it does (default: report only, nothing is written):

1. Inventory: list every package.* entry in the overlay profiles together
   with the current tree state (versions, keywords).
2. Resolvability: for each leaf profile, resolve the dependency closure of
   app-misc/my-world-meta with the real portage resolver in a clean,
   machine-independent sandbox and report every package that cannot be
   selected (missing keywords/masks, USE or REQUIRED_USE conflicts;
   findings that only mirror the host's own profile through portage's
   running-root settings are listed as artifacts). Leaves listed in
   CHECK_ATOMS are probed with a different atom (my_switch_stage builds
   the plain @system, without my-world-meta).
3. Plan: derive the package.accept_keywords entries that should exist,
   using these rules per package:
     - packages that have an ebuild in the overlay itself are always
       testing-keyworded; their entry is a versionless "cat/pkg ~<arch>"
       (no "=cat/pkg-ver" pin); live packages (9999*) are keyword-less
       and get "cat/pkg **"
     - everything else: masked versions are never candidates; no
       downgrades (the result is never below the current pin); no keyword
       for the arch: follow the amd64 keywords; only testing available:
       the newest version; a stable exists: the newest stable (a small
       downgrade until stable catches up); the entry goes away once
       stable is available
4. USE flags: for every package.use/force/mask entry check whether the
   package and the flags still exist, and whether the flag is already on
   (or off) by default in the profile context (global USE, ancestor
   profiles or the ebuild default USE).
5. Masks: for package.mask entries check whether the package/version still
   exists in the tree.

With --apply the planned package.accept_keywords changes are written back
into the overlay (package.use/mask changes are report-only).

Repos come from the host's /etc/portage/repos.conf; additional local
overlays that are not registered there (e.g. the switch overlay on a
maintenance machine) can be added with --extra-repo NAME=PATH.
"""

import argparse
import os
import re
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "lib")
)
# Keep the overlay tree clean: importing the shared library must not create
# __pycache__ directories inside the repository.
sys.dont_write_bytecode = True
import overlaydb as db  # noqa: E402

WORLD_META = "app-misc/my-world-meta"

# Leaves whose installability is checked with another atom than
# app-misc/my-world-meta (see PROFILES.md): the switch stage profile
# only builds the plain system, my-world-meta is not part of its world.
CHECK_ATOMS = {"my_switch_stage": ["@system"]}

# Deferred profiles: their package.* files may reference packages from an
# overlay that is not synced on the maintenance machine. Report them, never
# remove or rewrite their entries (see PROFILES.md).
DEFERRED_PROFILES = ("devices/switch", "my_switch_desktop", "my_switch_desktop_buildhost", "my_switch_stage")


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def newest_version(versions):
    best = None
    for v in versions:
        if best is None or db.vercmp(v.ver, best.ver) > 0:
            best = v
    return best


def maxver(vers):
    """Newest version string (Gentoo versioning)."""
    best = None
    for v in vers:
        if best is None or db.vercmp(v, best) > 0:
            best = v
    return best


def parse_entries(lines):
    """Parse package.* lines into entry dicts."""
    entries = []
    for line in lines:
        parsed = db.parse_package_line(line)
        if parsed is None:
            continue
        atom, rest = parsed
        cp, version = db.split_atom(atom)
        entries.append(
            {
                "line": line.rstrip("\n"),
                "atom": atom,
                "rest": rest,
                "cp": cp,
                "version": db.atom_version(version),
                "version_raw": version,
            }
        )
    return entries


version_constraint_matches = db.version_constraint_matches


def load_profile_files(overlay):
    """{profile_rel: {file_basename: [lines]}} for all package.* files."""
    return db.parse_profile_files(overlay)


def file_arch(overlay, rel, leaves):
    """Arch context for a profile file, or None for mixed/unknown.

    The arch comes from the leaves that use the file. A dir named after an
    actual arch (devices/amd64) stays unambiguous even without a leaf
    context (e.g. devices/arm64 is not in any leaf's chain yet).
    """
    archs = set()
    for _rel, leaf in leaves.items():
        if not leaf["resolved"]["ok"]:
            continue
        d = os.path.normpath(os.path.join(overlay, "profiles", rel))
        if any(pd == d for _r, pd in leaf["chain_overlay"]):
            archs.add(leaf["arch"])
    if len(archs) == 1:
        return archs.pop()
    m = re.match(r"^devices/(\w+)$", rel)
    if m and m.group(1) in db.KNOWN_ARCHES:
        return m.group(1)
    return None


def leaves_using(overlay, rel, leaves):
    """Leaf profiles whose resolved chain contains profile dir rel."""
    d = os.path.normpath(os.path.join(overlay, "profiles", rel))
    return [
        (lrel, leaf)
        for lrel, leaf in leaves.items()
        if leaf["resolved"]["ok"] and any(pd == d for _r, pd in leaf["chain_overlay"])
    ]


def overlay_repo_name(repos, overlay):
    """Repo name of the maintained overlay (matched by path), or None."""
    o = os.path.abspath(overlay)
    for name, path in repos.items():
        if os.path.abspath(path) == o:
            return name
    return None


def is_overlay_package(index, cp, own_repo):
    """True when the overlay itself provides an ebuild for cp.

    Convention: such packages are always testing-keyworded, and their
    accept_keywords entry is versionless ("cat/pkg ~<arch>"). Live
    packages (9999*) have no keywords at all and therefore use "**".
    The switch overlay is the one exception to the convention, but its
    packages are handled by the deferred switch profiles, not by this
    planner.
    """
    if not own_repo:
        return False
    return any(v.repo == own_repo for v in index.versions(cp))


def is_live_overlay_package(index, cp, own_repo):
    """True when every version of cp in the maintained overlay is live (9999*)."""
    if not own_repo:
        return False
    vers = [v for v in index.versions(cp) if v.repo == own_repo]
    return bool(vers) and all(v.ver.startswith("9999") for v in vers)


def overlay_expected_kw(index, cp, own_repo, arch):
    """Versionless accept_keywords token for an overlay package."""
    return "**" if is_live_overlay_package(index, cp, own_repo) else f"~{arch}"


def target_ver(index, cp, ver, include_masked=False):
    """The Version object for cp/ver in any repository, or None."""
    for v in index.versions(cp):
        if v.ver == ver and (include_masked or not v.masked):
            return v
    return None


def entry_accepts(rest, v, arch):
    """Does an accept_keywords entry accept version v?

    rest is the keyword part of the entry line. An empty rest means the
    entry has no keyword; portage then defaults to '~<arch>'. The token
    semantics follow portage's KeywordsManager._getMissingKeywords:
    a token matches when it is contained in the version's KEYWORDS -
    arch-specific tokens like "~amd64" therefore accept the version for
    EVERY profile arch, not only for the token's arch. '*' accepts any
    stable keyword, '~*' any testing keyword and '**' anything
    (including unkeyworded versions).
    """
    if v is None:
        # version not in the tree: cannot disprove that it is accepted
        return True
    if not rest:
        return v.keyword_status(arch) == "testing"
    for tok in rest:
        if tok == "**":
            return True
        if tok == "*":
            if any(not k.startswith("~") and not k.startswith("-") for k in v.keywords):
                return True
        elif tok == "~*":
            if any(k.startswith("~") for k in v.keywords):
                return True
        elif tok in v.keywords:
            return True
    return False


def chain_pins(leaf, cp):
    """Accept_keywords entries of the leaf's chain for cp."""
    out = []
    for _rel, d in leaf["chain_overlay"]:
        path = os.path.join(d, "package.accept_keywords")
        if not os.path.isfile(path):
            continue
        with open(path) as f:
            for e in parse_entries(f.readlines()):
                if e["cp"] == cp:
                    out.append(e)
    return out


# ---------------------------------------------------------------------------
# accept_keywords planning
# ---------------------------------------------------------------------------


def plan_accept_keywords(index, overlay, raw_files, leaves, own_repo=None):
    """Plan package.accept_keywords changes.

    own_repo is the repo name of the maintained overlay; packages it
    provides get a versionless "cat/pkg ~<arch>" entry (convention).

    Returns {file_relpath: {'remove': [...], 'update': [...], 'add': [...]}}
    plus a list of note strings.
    """
    notes = []
    plans = {}

    def plan_for(path_rel):
        return plans.setdefault(
            path_rel, {"remove": [], "update": [], "add": [], "unknown": []}
        )

    def newest_overlay_ver(cp):
        vers = [v for v in index.versions(cp) if v.repo == own_repo and not v.masked]
        return newest_version(vers)

    # existing entries
    for rel, files in sorted(raw_files.items()):
        if "package.accept_keywords" not in files or rel in DEFERRED_PROFILES:
            continue
        path_rel = f"profiles/{rel}/package.accept_keywords"
        plan = plan_for(path_rel)
        arch = file_arch(overlay, rel, leaves)
        if arch is None:
            notes.append(f"{rel}: mixed/unknown arch, entries planned per arch=amd64")
            arch = "amd64"
        for e in parse_entries(files["package.accept_keywords"]):
            cp = e["cp"]
            if cp is None:
                continue
            if is_overlay_package(index, cp, own_repo):
                v = newest_overlay_ver(cp)
                kw = overlay_expected_kw(index, cp, own_repo, arch)
                if e["version"] is None and e["rest"] == [kw]:
                    pass  # versionless entry with the expected keyword
                else:
                    plan["update"].append(
                        {
                            "old": e,
                            "cp": cp,
                            "line": f"{cp} {kw}",
                            "reason": f"overlay package: versionless '{kw}' entry",
                        }
                    )
                continue
            # no-downgrade floor: the entry's own pin
            floor = e["version"]
            target, kw, reason, known = db.plan_version(index, cp, arch, floor)
            if target is None and not known:
                plan["unknown"].append({**e, "reason": reason})
            elif target is None or kw is None:
                plan["remove"].append({**e, "reason": reason})
            elif e["version"] == target and entry_accepts(
                e["rest"], target_ver(index, cp, target), arch
            ):
                pass  # already correct (version and keyword both fine)
            else:
                plan["update"].append(
                    {
                        "old": e,
                        "cp": cp,
                        "version": target,
                        "kw": kw,
                        "line": f"={cp}-{target} {kw}",
                        "reason": reason,
                    }
                )

    # additions for closure packages that need an entry but have none.
    # Needs are collected as (cp, version, kw) groups; each group is placed
    # where all leaves that need it can see it: the deepest profile dir
    # shared by those leaves (least redundancy).
    groups = {}
    unknowns = []
    for lrel, leaf in sorted(leaves.items()):
        if not leaf["resolved"]["ok"]:
            continue
        for cp, sel_ver in sorted(leaf["needs_entry"].items()):
            floor = None
            for e in chain_pins(leaf, cp):
                if e["version"]:
                    cand = e["version"]
                    if floor is None or db.vercmp(cand, floor) > 0:
                        floor = cand
            if sel_ver:
                if floor is None or db.vercmp(sel_ver, floor) > 0:
                    floor = sel_ver

            if is_overlay_package(index, cp, own_repo):
                # convention: versionless testing entry (or '**' for live)
                kw = overlay_expected_kw(index, cp, own_repo, leaf["arch"])
                key = (cp, None, kw)
                grp = groups.setdefault(
                    key,
                    {
                        "cp": cp,
                        "version": None,
                        "kw": kw,
                        "line": f"{cp} {kw}",
                        "overlay": True,
                        "reason": "overlay package, testing by convention",
                        "leaves": [],
                    },
                )
                if lrel not in grp["leaves"]:
                    grp["leaves"].append(lrel)
                continue

            target, kw, reason, known = db.plan_version(index, cp, leaf["arch"], floor)
            sel = target_ver(index, cp, sel_ver) if sel_ver else None
            if sel is not None:
                reason += f"; resolver selects {sel.cpv}::{sel.repo}"
            if target is None:
                if not known:
                    atom = f"={cp}-{sel_ver}" if sel_ver else cp
                    unknowns.append(
                        {
                            "cp": cp,
                            "line": f"{atom}  (needs an entry)",
                            "reason": f"{reason} (needed by {lrel})",
                            "leaves": [lrel],
                        }
                    )
                continue
            if kw is None:
                continue  # the planned version needs no entry (stable)

            key = (cp, target, kw)
            grp = groups.setdefault(
                key,
                {
                    "cp": cp,
                    "version": target,
                    "kw": kw,
                    "line": f"={cp}-{target} {kw}",
                    "overlay": False,
                    "reason": reason,
                    "leaves": [],
                },
            )
            if lrel not in grp["leaves"]:
                grp["leaves"].append(lrel)

    def chain_dirs(lrel):
        return [r for r, _d in leaves[lrel]["chain_overlay"]]

    def effective_users(d, kw):
        """Resolved leaves that see dir d.

        A keyword entry is effective wherever it is read (tokens match
        the version's KEYWORDS, not the reading profile's arch), so
        chain membership alone decides; deferred chains only reach this
        through d in chain_dirs of resolved leaves.
        """
        return {
            l
            for l in leaves
            if leaves[l]["resolved"]["ok"] and d in chain_dirs(l)
        }

    def placement(leaves_rels, kw):
        """Deepest overlay dir shared by all given leaves' chains.

        Prefers a dir where the entry is effective for exactly the
        group's leaves, so entries are not placed where other profiles
        see them without needing them; otherwise minimizes effective
        extra users (deepest wins ties). Deferred dirs are never
        candidates; None when no non-deferred dir works.
        """
        chains = [chain_dirs(l) for l in leaves_rels]
        common = None
        for ch in chains:
            s = set(ch)
            common = s if common is None else common & s
        if not common:
            return None
        order = chains[0]
        group = set(leaves_rels)
        best = None
        for d in reversed(order):  # leaf side first: deepest match wins
            if d not in common or d in DEFERRED_PROFILES:
                continue
            eff = effective_users(d, kw)
            extras = len(eff - group)
            if eff == group:
                return d
            if best is None or extras < best[0]:
                best = (extras, d)
        return best[1] if best else None

    def in_all_chains(prof_rel, leaves_rels):
        d = os.path.normpath(os.path.join(overlay, "profiles", prof_rel))
        return all(
            any(pd == d for _r, pd in leaves[l]["chain_overlay"]) for l in leaves_rels
        )

    def leaf_has_entry(grp, lrel):
        v = (
            newest_overlay_ver(grp["cp"])
            if grp["overlay"]
            else target_ver(index, grp["cp"], grp["version"])
        )
        for _rel, d in leaves[lrel]["chain_overlay"]:
            path = os.path.join(d, "package.accept_keywords")
            if not os.path.isfile(path):
                continue
            with open(path) as f:
                for e in parse_entries(f.readlines()):
                    if e["cp"] != grp["cp"]:
                        continue
                    if grp["overlay"]:
                        if e["version"] is not None:
                            continue
                    elif (
                        e["version"] is not None
                        and not version_constraint_matches(
                            e["version_raw"], grp["version"]
                        )
                    ):
                        continue
                    if entry_accepts(e["rest"], v, leaves[lrel]["arch"]):
                        return True
        return False

    def covered(grp):
        # a planned update to the same line, in a dir all leaves see, suffices
        for path_rel, plan in plans.items():
            if any(u["line"] == grp["line"] for u in plan["update"]):
                prof = path_rel[len("profiles/") : -len("/package.accept_keywords")]
                if in_all_chains(prof, grp["leaves"]):
                    return True
        return all(leaf_has_entry(grp, l) for l in grp["leaves"])

    for key in sorted(groups, key=lambda k: (k[0], k[1] or "", k[2])):
        grp = groups[key]
        if covered(grp):
            continue
        cand = placement(grp["leaves"], grp["kw"])
        if cand is None:
            notes.append(
                f"{grp['cp']}: no non-deferred dir can host the entry, not "
                f"planned (needed by {', '.join(grp['leaves'])})"
            )
            continue
        path_rel = f"profiles/{cand}/package.accept_keywords"
        plan_for(path_rel)["add"].append(
            {
                "cp": grp["cp"],
                "version": grp["version"],
                "kw": grp["kw"],
                "line": grp["line"],
                "reason": f"{grp['reason']} (needed by {', '.join(grp['leaves'])})",
            }
        )

    for u in unknowns:
        cand = placement(u["leaves"], "**")
        if cand is None:
            cand = u["leaves"][0]
        plan_for(f"profiles/{cand}/package.accept_keywords")["unknown"].append(u)

    # merge adds per (file, cp, version, keyword): identical entries from
    # several leaves collapse; distinct versions or keywords stay, because
    # different leaves may need different pins for the same package
    for plan in plans.values():
        merged = {}
        for e in plan["add"]:
            merged.setdefault((e["cp"], e["version"], e["kw"]), e)
        plan["add"] = sorted(
            merged.values(), key=lambda e: (e["cp"], e["version"] or "")
        )
    for path_rel, plan in sorted(plans.items()):
        by_cp = {}
        for e in plan["add"]:
            by_cp.setdefault(e["cp"], []).append(e["version"] or "<no version>")
        for cp, vers in sorted(by_cp.items()):
            if len(set(vers)) > 1:
                notes.append(
                    f"{path_rel}: {cp} planned at several versions "
                    f"({', '.join(dict.fromkeys(vers))}); one entry per leaf need"
                )

    return plans, notes


# ---------------------------------------------------------------------------
# USE flag analysis
# ---------------------------------------------------------------------------


def use_flag_report(index, overlay, raw_files, leaves, repos=None):
    """Check all package.use/force/mask entries.

    Returns {(rel, fname): [line report dicts]}
    """
    report = {}
    for rel, files in sorted(raw_files.items()):
        if rel in DEFERRED_PROFILES:
            continue
        for fname in sorted(files):
            if not fname.startswith("package.use"):
                continue
            using = leaves_using(overlay, rel, leaves)
            contexts = using or [("(no resolvable leaf uses this file)", None)]
            exclude = os.path.join(overlay, "profiles", rel, fname)
            arch = file_arch(overlay, rel, leaves) or "amd64"
            for e in parse_entries(files[fname]):
                cp = e["cp"]
                if cp is None:
                    continue
                vers = index.versions(cp)
                row = {"line": e["line"].strip(), "cp": cp, "flags": e["rest"], "checks": []}
                if not vers:
                    row["checks"].append(
                        "package not in any visible repository -> REMOVE entry "
                        "(unless it lives in an overlay not synced on this machine)"
                    )
                    report.setdefault((rel, fname), []).append(row)
                    continue
                # check against the version the profile will actually use
                t, _kw, _reason, _known = db.plan_version(index, cp, arch, e["version"])
                base = (target_ver(index, cp, t) if t else None) or newest_version(vers)
                for flag in e["rest"]:
                    name = flag.lstrip("+-")
                    iuse_versions = [v for v in vers if name in v.iuse]
                    if not iuse_versions:
                        row["checks"].append(
                            f"flag '{name}' not in IUSE of any {cp} version -> stale"
                        )
                        continue
                    if name not in base.iuse:
                        # the flag exists in other versions/slots of the
                        # package; the entry is kept on purpose (e.g. X
                        # consistency: the profile pins X where the version
                        # actually used by the X11 apps has the flag)
                        ex = iuse_versions[0]
                        row["checks"].append(
                            f"flag '{name}' not in IUSE of planned "
                            f"{base.cpv}::{base.repo}, but exists in other "
                            f"versions/slots (e.g. {ex.cpv}::{ex.repo}); "
                            f"applies when that version/slot is selected"
                        )
                    for lrel, leaf in contexts:
                        if leaf is None:
                            leaf_use, puse, forced, masked = set(), [], set(), set()
                        else:
                            state = db.profile_use_state(
                                leaf["resolved"]["chain"][-1], repos=repos
                            )
                            leaf_use = set(state["use"])
                            forced = set(state["force"].get(None, set()))
                            forced.update(state["force"].get(cp, set()))
                            masked = set(state["mask"].get(None, set()))
                            masked.update(state["mask"].get(cp, set()))
                            puse = []
                            for d in leaf["resolved"]["chain"]:
                                pf = os.path.join(d, "package.use")
                                if pf == exclude or not os.path.isfile(pf):
                                    continue
                                with open(pf) as f:
                                    for e2 in parse_entries(f.readlines()):
                                        if e2["cp"] == cp:
                                            puse.append((e2["rest"], os.path.basename(d)))
                                        elif e2["cp"] is None:
                                            puse.append((e2["rest"], os.path.basename(d)))

                        on, off = [], []
                        if name in base.use_default:
                            on.append("ebuild default USE")
                        else:
                            off.append("ebuild default USE")
                        if name in leaf_use or name in forced:
                            on.append("profile global USE / use.force")
                        if f"-{name}" in leaf_use or name in masked:
                            off.append("profile global USE / use.mask")
                        for flags, src in puse:
                            if name in flags:
                                on.append(f"profile package.use ({src})")
                            if f"-{name}" in flags:
                                off.append(f"profile package.use ({src})")
                        if name in forced:
                            on.append("profile package.use.force")
                        if name in masked:
                            off.append("profile package.use.mask")
                        if flag.startswith("-"):
                            if on:
                                verdict = "needed (would be on by default: " + "; ".join(on) + ")"
                            else:
                                verdict = "redundant (off by default)"
                        else:
                            if on:
                                verdict = "redundant (on by default: " + "; ".join(on) + ")"
                            elif off:
                                verdict = "needed (would be off by default: " + "; ".join(off) + ")"
                            else:
                                verdict = "needed"
                        row["checks"].append(f"[{lrel}] {flag}: {verdict}")
                report.setdefault((rel, fname), []).append(row)
    return report


def mask_report(index, raw_files):
    report = {}
    for rel, files in sorted(raw_files.items()):
        if "package.mask" not in files or rel in DEFERRED_PROFILES:
            continue
        rows = []
        for e in parse_entries(files["package.mask"]):
            cp = e["cp"]
            if cp is None:
                rows.append((e, "not a CP atom -> check manually"))
                continue
            vers = index.versions(cp)
            if not vers:
                rows.append((e, "package not in any repository -> REMOVE entry"))
            elif e["version_raw"] is not None and not any(
                version_constraint_matches(e["version_raw"], v.ver) for v in vers
            ):
                rows.append((e, "matches no version in tree -> REMOVE entry"))
            elif not any(
                version_constraint_matches(e["version_raw"], v.ver)
                for v in vers
                if not v.masked
            ):
                rows.append((e, "only matches masked versions -> redundant"))
            else:
                rows.append((e, "active"))
        report[rel] = rows
    return report


# ---------------------------------------------------------------------------
# resolver
# ---------------------------------------------------------------------------


def print_resolution(rel, leaf):
    if not leaf["resolved"]["ok"]:
        print(f"  {rel}: UNRESOLVABLE - {leaf['resolved']['error']}")
        return
    res = leaf["resolver"]
    if res is None:
        print(f"  {rel}: skipped (--no-resolve)")
        return
    if "error" in res:
        print(f"  {rel}: resolver error: {res['error']}")
        return
    signals = (
        any(res["unmask_lines"].values())
        or res["use_lines"]
        or res.get("missing_use_deps")
        or res["not_selected"]
        or res["conflicts"]
        or res["slot_conflicts"]
    )
    artifacts = res.get("host_artifact_hints") or []
    # an abort caused only by artifacts of the host's running-root
    # settings is not a profile gap (see filter_host_artifact_hints)
    broken = signals or (res["exit"] != 0 and not artifacts)
    status = "OK" if not broken else "BROKEN"
    if artifacts and not signals:
        status += f" (aborted on {len(artifacts)} host-profile artifact(s) only)"
    atoms = CHECK_ATOMS.get(rel)
    atom_note = "" if atoms is None else ", atom: " + " ".join(atoms)
    print(
        f"  {rel}: {status} "
        f"({len(res['selected'])} packages, arch={leaf['arch']}{atom_note})"
    )
    for kind in ("mask", "keyword"):
        for m in res["unmask_lines"].get(kind, []):
            print(f"      {kind}:        {m}")
    for m in res.get("missing_use_deps", []):
        print(f"      use dep:      {m}")
    for m in artifacts:
        print(f"      artifact:     {m} (host-profile sandbox view)")
    for u in res["use_lines"]:
        print(f"      use change: {u}")
    for ns in res["not_selected"]:
        print(f"      not selected: {ns['cp']} ({ns['slot']})")
    for c in res["conflicts"]:
        for ln in c:
            print(f"      conflict:   {ln}")
    for sc in res["slot_conflicts"]:
        print(f"      slot conflict: {sc}")
    for w in res["warnings"]:
        print(f"      warning:    {w}")
    if broken and res["exit"] != 0 and not (
        signals or artifacts or res["warnings"]
    ):
        # emerge aborted without any recognized block: show what it said
        for ln in [x for x in res["raw"][1].splitlines() if x.strip()][-4:]:
            print(f"      stderr:     {ln.strip()}")


def _atom_use_parts(atom):
    """Split an atom into (cp, version, USE flags required on).

    Unconditional flags are the requirement; conditional tokens like
    python_targets_python3_12(-)? or X? are only used when the atom has
    no unconditional flag (emerge then mirrors the parent's state,
    which the profile itself settles). "-flag" requires the flag off
    and is not checked here.
    """
    use_part = ""
    base = atom
    if "[" in atom:
        base, rest = atom.split("[", 1)
        use_part = rest.split("]", 1)[0]
    cp, ver = db.split_atom(base.split("::", 1)[0])
    req = set()
    cond = set()
    for t in use_part.split(","):
        if not t or t.startswith("-"):
            continue
        if t.endswith("?"):
            cond.add(t.split("(")[0].rstrip("?"))
        else:
            req.add(t)
    return cp, ver, (req or cond)


def _settled_for(sandbox, cp):
    """Flags the profile state enables for cp (global USE incl.
    USE_EXPAND, package.use.force, minus package.use.mask)."""
    settled = set(sandbox.global_use)
    if cp and cp in sandbox.forced_use:
        settled |= sandbox.forced_use[cp]
    if cp and cp in sandbox.masked_use:
        settled -= sandbox.masked_use[cp]
    return settled


def filter_host_artifact_hints(result, leaf, index, sandbox):
    """Move hints caused by the host's running-root settings aside.

    portage's create_trees() always adds a settings instance for the
    host root ("/") when emerge runs with ROOT != "/" (the sandbox
    case), built from the host's /etc/portage. depgraph resolves
    build-time dependencies against that running root, so on a foreign
    arch or a machine with different profile USE the resolver can emit
    keyword hints carrying the host arch or complain "no ebuilds built
    with USE flags" for flags the sandbox profile actually enables.
    Such hints are sandbox artifacts, not profile gaps: filter them
    when the leaf really accepts the version/flag (on its own machine
    emerge would not have listed it).
    """
    artifacts = result.setdefault("host_artifact_hints", [])
    arch = leaf["arch"]
    lines = result["unmask_lines"].get("keyword") or []
    if lines and arch is not None and arch != db.host_arch():
        kept = []
        for m in lines:
            parts = m.split()
            cp, ver_raw = db.split_atom(parts[0])
            ver = db.atom_version(ver_raw)
            v = target_ver(index, cp, ver, include_masked=True) if cp and ver else None
            covered = (
                v is not None
                and any(
                    (
                        e["version"] is None
                        or version_constraint_matches(e["version_raw"], ver)
                    )
                    and entry_accepts(e["rest"], v, arch)
                    for e in chain_pins(leaf, cp)
                )
            )
            if covered:
                result["host_artifact_hints"].append(m)
            else:
                kept.append(m)
        result["unmask_lines"]["keyword"] = kept

    # "no ebuilds built with USE flags to satisfy" errors and
    # "could satisfy ... have been masked" blocks from a dependency
    # edge: an artifact when the profile's own state enables the
    # required flags (e.g. libdrm[video_cards_intel] via VIDEO_CARDS,
    # libselinux[python] via package.use.force, libxfce4windowing[X?]
    # via the profile's X). The header decides for its candidates.
    deps = result.get("missing_use_deps") or []
    kept_deps = []
    keep_block = True
    for m in deps:
        hm = re.search(r'(?:could satisfy|to satisfy) "([^"]+)"', m)
        if hm:
            cp, _ver, flags = _atom_use_parts(hm.group(1))
            keep_block = not (flags and flags <= _settled_for(sandbox, cp))
            if keep_block:
                kept_deps.append(m)
            else:
                result["host_artifact_hints"].append(
                    "%s (profile state enables the USE condition)" % m
                )
            continue
        if keep_block:
            kept_deps.append(m)
    result["missing_use_deps"] = kept_deps


def run_resolvers(overlay, leaves, sandbox, index):
    """Run the my-world-meta resolution for every resolvable leaf.

    Fills leaf['resolver'] and leaf['needs_entry'] ({cp: selected_ver or
    None}). A cp ends up in needs_entry when
    - portage reports a necessary mask or keyword change
      (missing keywords/masks; artifacts of the host's running-root
      settings are filtered out, see filter_host_artifact_hints), or
    - a REQUIRED package was not selected, or
    - the resolver selected a non-stable version without any pin in the
      leaf's profile chain (i.e. the overlay itself lacks the entry).
    """
    for rel, leaf in leaves.items():
        if not leaf["resolved"]["ok"]:
            leaf["resolver"] = {"error": leaf["resolved"]["error"]}
            continue
        sandbox.prepare(overlay, rel)
        result = sandbox.run(CHECK_ATOMS.get(rel, [WORLD_META]))
        filter_host_artifact_hints(result, leaf, index, sandbox)
        leaf["resolver"] = result
        needs = {}
        for kind_lines in result["unmask_lines"].values():
            for m in kind_lines:
                cp, ver = db.split_atom(m.split()[0])
                if cp:
                    needs.setdefault(cp, db.atom_version(ver))
        for ns in result["not_selected"]:
            needs.setdefault(ns["cp"], None)
        for s in result["selected"]:
            vers = index.versions(s["cp"])
            v = next(
                (x for x in vers if x.ver == s["ver"] and x.repo == s["repo"]),
                None,
            )
            v = v or next((x for x in vers if x.ver == s["ver"]), None)
            if v is None or v.keyword_status(leaf["arch"]) == "stable":
                continue
            pins = [e["version"] for e in chain_pins(leaf, s["cp"]) if e["version"]]
            if not pins:
                needs.setdefault(s["cp"], s["ver"])
        leaf["needs_entry"] = needs


def apply_plans(overlay, plans):
    """Write planned accept_keywords changes into the overlay files.

    Returns the number of files written.
    """
    changed = 0
    for path_rel, plan in sorted(plans.items()):
        profile_rel = path_rel[len("profiles/") : -len("/package.accept_keywords")]
        if profile_rel in DEFERRED_PROFILES:
            continue
        if not (plan["remove"] or plan["update"] or plan["add"]):
            continue
        path = os.path.join(overlay, path_rel)
        if os.path.isfile(path):
            with open(path) as f:
                lines = f.read().splitlines()
        else:
            lines = []
        remove_atoms = {e["atom"] for e in plan["remove"]}
        update_map = {u["old"]["atom"]: u["line"] for u in plan["update"]}
        out = []
        seen_entry_lines = set()
        for line in lines:
            parsed = db.parse_package_line(line)
            if parsed is None:
                out.append(line)
                continue
            atom, _rest = parsed
            if atom in remove_atoms:
                continue
            new = update_map.get(atom, line)
            if new in seen_entry_lines:
                continue  # drop duplicate entry lines
            seen_entry_lines.add(new)
            out.append(new)
        if plan["add"]:
            if out and out[-1].strip():
                out.append("")
            managed = "# entries maintained by skills/overlay-maintenance"
            if not any(l.strip() == managed for l in out):
                out.append(managed)
            for e in plan["add"]:
                out.append(e["line"])
        with open(path, "w") as f:
            f.write("\n".join(out) + "\n")
        print(f"applied: {path_rel}")
        changed += 1
    return changed


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(
        description="Maintain the package.* files of the bell07 overlay."
    )
    ap.add_argument(
        "--overlay",
        default="/var/db/repos/bell07",
        help="path to the overlay (default: %(default)s)",
    )
    ap.add_argument(
        "--profiles",
        default=None,
        help="comma separated leaf profiles to process (default: all)",
    )
    ap.add_argument(
        "--sandbox",
        default="/tmp/opencode/overlay-maintenance/sandbox",
        help="sandbox directory for resolver runs (default: %(default)s)",
    )
    ap.add_argument(
        "--no-resolve",
        action="store_true",
        help="skip the my-world-meta resolver runs (static analysis only)",
    )
    ap.add_argument(
        "--extra-repo",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="add a local overlay to the repo map (repeatable); use this for "
        "overlays that are not in the host's repos.conf, e.g. the switch "
        "overlay when maintaining the switch profiles",
    )
    ap.add_argument(
        "--video-cards",
        default="i915 intel radeon radeonsi amdgpu",
        help="VIDEO_CARDS for the clean sandbox make.conf (default: %(default)s; "
        "Nvidia/nouveau is deliberately avoided; pass '' to leave the "
        "gentoo profile default untouched)",
    )
    ap.add_argument(
        "--accept-license",
        default="*",
        help="ACCEPT_LICENSE for the clean sandbox make.conf (default: %(default)s; "
        "license acceptance is a machine decision, not an overlay task)",
    )
    ap.add_argument(
        "--apply",
        action="store_true",
        help="write the planned package.accept_keywords changes into the overlay",
    )
    args = ap.parse_args()

    overlay = os.path.normpath(args.overlay)
    if not os.path.isdir(os.path.join(overlay, "profiles")):
        sys.exit(f"error: {overlay} does not look like an overlay")

    repos, main_repo = db.load_repos()
    for spec in args.extra_repo:
        if "=" not in spec:
            sys.exit(f"error: --extra-repo expects NAME=PATH, got {spec!r}")
        name, path = spec.split("=", 1)
        path = os.path.abspath(path)
        if not os.path.isdir(os.path.join(path, "profiles")):
            sys.exit(f"error: {path} does not look like an overlay (no profiles/)")
        if name in repos:
            print(f"note: repo '{name}' already in repos.conf, ignoring --extra-repo")
            continue
        repos[name] = path
        print(f"note: using extra repo '{name}' = {path}")
    index = db.TreeIndex(repos, main_repo=main_repo)
    own_repo = overlay_repo_name(repos, overlay)
    raw_files = load_profile_files(overlay)

    leaves_all = db.leaf_profiles(overlay)
    if args.profiles:
        wanted = set(args.profiles.split(","))
        leaves_all = [p for p in leaves_all if p in wanted]

    # --- per-leaf state ----------------------------------------------------
    leaves = {}
    for rel in leaves_all:
        d = os.path.join(overlay, "profiles", rel)
        resolved = db.resolve_profile(d, repos=repos)
        arch = resolved.get("arch")
        leaves[rel] = {
            "rel": rel,
            "dir": d,
            "resolved": resolved,
            "arch": arch,
            "chain_overlay": db.chain_profile_dirs(resolved["chain"], overlay)
            if resolved["ok"]
            else [],
            "needs_entry": {},
            "resolver": None,
        }

    # --- resolver runs ------------------------------------------------------
    sandbox = (
        db.ResolverSandbox(
            args.sandbox,
            repos=repos,
            main_repo=main_repo,
            video_cards=args.video_cards,
            accept_license=args.accept_license,
        )
        if not args.no_resolve
        else None
    )
    if sandbox is not None:
        run_resolvers(overlay, leaves, sandbox, index)

    # --- report -------------------------------------------------------------
    print("bell07 overlay package.* maintenance report")
    print(f"overlay:        {overlay}")
    print(f"main repo:      {main_repo}")
    print()

    # 1. inventory
    print("## 1. package.accept_keywords inventory")
    for rel, files in sorted(raw_files.items()):
        if "package.accept_keywords" not in files:
            continue
        print(f"\n### profiles/{rel}/package.accept_keywords")
        if rel in DEFERRED_PROFILES:
            print("  (deferred profile: entries are preserved, see PROFILES.md)")
        for e in parse_entries(files["package.accept_keywords"]):
            cp = e["cp"]
            if cp is None:
                print(f"  {e['line'].strip():58} (not a CP atom)")
                continue
            best = index.best(cp, file_arch(overlay, rel, leaves) or "amd64")
            best_txt = ", ".join(
                f"{k}={v.ver if v else '-'}" for k, v in best.items()
            )
            print(f"  {e['line'].strip():58} {best_txt}")

    # 2. resolvability
    print("\n## 2. my-world-meta resolvability")
    for rel, leaf in leaves.items():
        print_resolution(rel, leaf)

    # 3. plan
    print("\n## 3. planned package.accept_keywords changes")
    plans, notes = plan_accept_keywords(index, overlay, raw_files, leaves, own_repo)
    any_change = False
    for path_rel in sorted(plans):
        plan = plans[path_rel]
        if not (plan["remove"] or plan["update"] or plan["add"] or plan["unknown"]):
            continue
        if plan["remove"] or plan["update"] or plan["add"]:
            any_change = True
        print(f"\n### {path_rel}")
        for e in plan["remove"]:
            print(f"  REMOVE: {e['line'].strip():58} <- {e['reason']}")
        for u in plan["update"]:
            old = u["old"]["line"].strip()
            print(f"  UPDATE: {old:58} <- {u['reason']}")
            print(f"          new: {u['line']}")
        for e in plan["add"]:
            print(f"  ADD:    {e['line'].strip():58} <- {e['reason']}")
        for e in plan["unknown"]:
            print(f"  UNKNOWN: {e['line'].strip():58} <- {e['reason']}")
    if not any_change:
        print("  no changes planned")
    for n in notes:
        print(f"  note: {n}")

    # 4. use flags
    print("\n## 4. package.use / force / mask entries")
    use_report = use_flag_report(index, overlay, raw_files, leaves, repos=repos)
    for (rel, fname), rows in use_report.items():
        print(f"\n### profiles/{rel}/{fname}")
        for row in rows:
            print(f"  {row['line'].strip():58}")
            for c in row["checks"]:
                print(f"    {c}")

    # 5. masks
    print("\n## 5. package.mask entries")
    mask_rep = mask_report(index, raw_files)
    for rel, rows in mask_rep.items():
        print(f"\n### profiles/{rel}/package.mask")
        for e, status in rows:
            print(f"  {e['line'].strip():58} {status}")

    # --- apply ---------------------------------------------------------------
    if args.apply:
        print("\n## 6. applying package.accept_keywords changes")
        plans_to_apply = plans
        for round_no in range(1, 4):
            n = apply_plans(overlay, plans_to_apply)
            if n == 0 or sandbox is None or round_no == 3:
                break
            print(f"round {round_no}: {n} file(s) written, re-running resolvers")
            raw_files = load_profile_files(overlay)
            run_resolvers(overlay, leaves, sandbox, index)
            plans_to_apply, _notes = plan_accept_keywords(
                index, overlay, raw_files, leaves, own_repo
            )
        print("note: package.use/mask changes are report-only in this draft")

        # verify: re-run the resolvers against the updated overlay
        if sandbox is not None:
            print("\n## 7. my-world-meta resolvability after apply")
            run_resolvers(overlay, leaves, sandbox, index)
            for rel, leaf in leaves.items():
                print_resolution(rel, leaf)

    return 0


if __name__ == "__main__":
    sys.exit(main())
