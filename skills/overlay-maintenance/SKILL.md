---
name: overlay-maintenance
description: Use this skill when maintaining the bell07 Gentoo overlay - its profile package.* files, ebuilds, Manifests, or checking that the overlay's world resolves per profile.
---

# Overlay maintenance

## Objective

Perform the requested maintenance task on the bell07 overlay, following
the task-specific rules in its TASK.md and the repository's own
conventions.

## Tasks

| Task | When to use | Rules and entry point |
| --- | --- | --- |
| Profile maintenance | updating `profiles/**/package.*` files, checking USE flags or masks, verifying that `app-misc/my-world-meta` resolves per leaf profile | `tasks/profile-maintenance/TASK.md`, script `tasks/profile-maintenance/scripts/maintain_profiles.py` |

## Conventions

- Overlay root: `/var/db/repos/bell07` (repo name `bell07`).
- Shared code for all tasks lives in `lib/` (currently `overlaydb.py`:
  repo loading, tree index, profile discovery and resolution, version
  planning rules, the `emerge -pv` resolver sandbox). Task scripts add
  `lib/` to `sys.path` and import from it; code that only one task
  needs stays in that task's `scripts/`.
- Temporary and working files go under
  `/tmp/opencode/overlay-maintenance/`, never into the overlay tree.
- Repository rules (commits, Manifest regeneration, package renames,
  `pkgdev manifest`) are owned by the overlay's `AGENTS.md`; follow them.

## Adding a task

1. Create `tasks/<task-name>/` with a `TASK.md` (Objective, Context,
   Workflow, Constraints - same shape as the existing tasks) and a
   `scripts/` directory with the entry-point scripts.
2. Move code that more than one task needs into `lib/`.
3. Add a row to the Tasks table above.
