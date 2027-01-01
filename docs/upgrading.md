# Upgrading to the event ledger

Scope: moving an existing installation from the old Decision Trail (`trail.db`) to the event ledger, and going back.

**[← README](../README.md)** · [Configuration](configuration.md) · [CLI, tools and API](cli-and-tools.md)

## In short

- **Who is affected:** every installation that has used Factonio v0.5.2 or earlier, or a version of `main` that still wrote `trail.db`. A new installation needs nothing.
- **What you do:** run `hermes factonio ledger switch` once, in your own terminal. Until then the new version starts no work.
- **History starts empty.** Your old history is kept as a read-only file, but Factonio can no longer show it.
- **Open work does not carry over.** Finish it before you update. `hermes factonio status` in the old version is the sure way to see what is open. The switch lists what the old history and its Cards do not show as finished, with the reason, and asks before it leaves it behind. Old records can miss something, so do not rely on that list alone.
- **You approve every project's commands again.** Repositories and their policies stay.
- **You can go back until the first change lands.** After that, going back would lose the record of it.

## Before you update

1. Note the version you run now. You need it to go back.

   ```bash
   git -C "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio" rev-parse HEAD
   ```

2. Finish open work and answer what waits for you. `hermes factonio status` lists the Cards. Put away what you no longer need with `hermes factonio archive <workstream>`.
3. Close Hermes Desktop and stop the gateway with `hermes gateway stop`, so that no old process keeps writing.

## Update and switch

1. Update with `hermes plugins update factonio`. In a linked checkout, use `git pull`.
2. Run `hermes factonio ledger switch`. Read what it says will change and what will not carry over, then type the code it shows. Anything else cancels and changes nothing.
3. Start Hermes again with `hermes gateway start` and check it with `hermes factonio doctor`.
4. Approve each project's commands with `hermes factonio harness approve <repo>`.

The switch backs up the old history and every board, and tests that backup, before it changes anything. It prints where it keeps them. If it is interrupted, run it again. If it then names another command, run that one first.

## If the switch refuses

- **Work is open.** [Go back](#going-back) to finish it, or use `hermes factonio archive <workstream>` to put it away without changing Git. If a worker has stopped but its Card still says running, first run `hermes kanban reclaim <card>` on that board.
- **An older process put `trail.db` back.** Stop that process. Move the file, and any `trail.db-wal`, `trail.db-shm` and `trail.db-journal`, to a folder of your own. Then run the command again.

A missing, empty or damaged `trail.db` does not stop you. The switch keeps a damaged file exactly as it is, with the files beside it, but its list of open work may then be incomplete. If `trail.db` was missing, there is no old history to go back to.

## Going back

If you have switched, and nothing has landed since, stop work and return the old history first. If this is interrupted, run it again:

```bash
hermes factonio ledger switch-back
```

If the switch was refused or you never ran it, skip that step. Then install the version you noted. For v0.5.2 that is `1dd42ab2001653e820db777133d9358c82c7193e`.

```bash
hermes plugins install --force --enable --ref <old commit> https://github.com/omnim-ai/factonio
```

In a linked checkout, use `git switch --detach <old commit>` instead. Going back does not undo Cards or Git.

Hermes now keeps that version: `hermes plugins update` refuses, and a plain reinstall stays on it. To update again, name the new commit:

```bash
git ls-remote https://github.com/omnim-ai/factonio main
hermes plugins install --force --enable --ref <new commit> https://github.com/omnim-ai/factonio
```

## Automatic updates

Hermes updates plugins by itself. A Hermes from November 2026 or later holds this update until you approve it, because it adds a tool. An older one may install it without asking if you installed Factonio from Git. Factonio then starts no work and names the switch command, and nothing is lost.
