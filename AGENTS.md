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

## Verification

- `repoman check` before committing; report missing tools to the maintainer
  instead of installing them.
