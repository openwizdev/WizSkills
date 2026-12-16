# Plan width and path collisions

Before a plan graph goes to approval, `scripts/width.py` measures how much of the plan can run in parallel and where parallel builders would collide. `scripts/request.py` runs it once before emitting a `plan_approval` card and prints the summary on the card.

## Reading the numbers

- **Buildable share (`startable / total`):** open drafted tickets with zero open blockers divided by all open drafted tickets. A fully serial chain of 3 tickets is `1/3` (`0.33`); 3 independent tickets are `3/3` (`1.00`).
- **Buildable floor:** read from `Buildable floor` in `docs/agents/fleet.md` (either a table row `| Buildable floor | 0.7 |` or a line `Buildable floor: 0.7`). When absent, the default floor is `0.6`. Below the floor, `scripts/request.py` refuses approval unless `--width-override "<one-line reason>"` is passed; that reason is printed on the approval card.
- **Owned-path overlaps (`collisions`):** every pair of distinct open tickets in the same repository whose owned paths overlap where **not both** bullets carry `(shared`. Two `(shared` bullets on the same path are not an overlap; one `(shared` bullet and one exclusive bullet are an overlap.
- **Hottest shared file and seam proposal:** the file involved in the most collisions (or touched by the most tickets) and one proposed seam ticket to break the fan-in before those tickets start.

## Keeping plans wide: new files over shared registries

Merge conflicts between parallel builders happen when multiple tickets edit one central file (a `lib.rs`, `index.ts`, CLI registry or monolithic test file).

- **Prefer folder per feature:** give each feature ticket its own new folder or module file instead of appending to one shared file.
- **Cut one seam ticket first:** when features must register with a shared module, land one small upfront seam ticket that adds the shared contract fields, empty submodules or directory-based discovery. Every feature ticket then owns only its new file and starts in parallel with zero overlap.
- **Reserve `(shared` for tiny additive lines:** use `(shared: ...)` only when two tickets truly must touch the same file at disjoint lines, and mark both bullets `(shared` so the planner knows the sharing is intentional.
