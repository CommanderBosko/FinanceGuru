---
name: release-to-hosts
description: Get merged FinanceGuru changes onto the machines. Checks whether the NixOS flake.lock is behind FinanceGuru's main, bumps only the financeguru input through a PR, and says which hosts to rebuild. Use when the user says "release to hosts", "release-to-hosts", "get this on my machines", "are my machines behind", or "bump the financeguru lock".
---

# Release to Hosts

A merged PR here reaches no machine until the NixOS repo's lock moves to it and each host rebuilds. (Bucket: Orchestration)

## Steps

### 1. Check how far behind the lock is

```bash
.claude/skills/release-to-hosts/scripts/check-lag.sh
```

- `status: up-to-date` or `docs-only`: say so and stop. This only covers the lock; whether a host has actually rebuilt is NixOS's `deploy-state` skill (`/home/bosko/NixOS/.claude/skills/deploy-state/SKILL.md`).
- `ci` other than `success`: stop and report it. Use `watch-ci`.
- `open-pr` other than `none`: report that PR and stop. Don't open a second one.

### 2. Confirm

Say what is waiting, in plain words from the commit list, then ask with **AskUserQuestion**: **Open the bump PR** / **Just report**.

### 3. Bump in a separate worktree

Never bump in `/home/bosko/NixOS` itself: it may be on a feature branch with someone's uncommitted work.

```bash
git -C /home/bosko/NixOS worktree add --no-track -b chore/bump-financeguru-<latest> <scratchpad>/nixos-bump origin/main
nix flake update financeguru --flake <scratchpad>/nixos-bump
git -C <scratchpad>/nixos-bump diff flake.lock
```

The diff must touch only the `financeguru` node, and the new `rev` must match `latest` from step 1. If `main` moved in between, run step 1 again.

### 4. Build every host that installs it

Run as a background command, with one target per name in `hosts:`:

```bash
nix build --keep-going --no-link <scratchpad>/nixos-bump#nixosConfigurations.<host>.config.system.build.toplevel
```

An eval or dry run is not enough: it can't see a package that fails to compile. If the build fails, commit nothing, report the failure, and remove the worktree and branch you just made.

### 5. Open the PR

In the worktree, commit `flake.lock` as `chore(flake): bump financeguru to <latest>`, push the branch, and run `gh pr create -R CommanderBosko/NixOS --base main` with the commit list in the body. Then `git -C /home/bosko/NixOS worktree remove <scratchpad>/nixos-bump`. Don't merge; if the user asks for that, use `land-prs`.

### 6. Report

Give the PR link and say the machines still run the old version. After the merge, on each host in `hosts:`, the user pulls `main` in `~/NixOS`, runs `nh os boot /home/bosko/NixOS` and reboots. Never run the rebuild or activation yourself.

## Scripts

- `scripts/check-lag.sh [LOCKED_REV]` — prints the locked and latest revisions, status, hosts, CI result, any open bump PR and the waiting commits. Step 1 calls it.
