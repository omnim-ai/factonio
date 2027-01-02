# Upgrading to the event ledger

Scope: moving an existing installation from the old Decision Trail (`trail.db`) to the event ledger, and going back.

**[← README](../README.md)** · [Configuration](configuration.md) · [CLI, tools and API](cli-and-tools.md)

## In short

- **Who is affected:** every installation that has used Factonio v0.5.2 or earlier, or a version of `main` that still wrote `trail.db`. A new installation needs nothing.
- **What you do:** run `hermes factonio ledger switch` once, in your own terminal. Until then the new version starts no work.
- **History starts empty.** Your old history is kept as a read-only file, but Factonio can no longer show it.
- **Open work does not carry over.** Finish it before you update. `hermes factonio status` in the old version is the sure way to see what is open.
  - An unfinished Card **stops** the switch until you finish it or put it away.
  - Anything else that the old history does not show as finished is **listed** with the reason, and stays behind once you confirm. Old records can miss something, so do not rely on that list alone.
- **You approve every project's commands again.** Repositories and their policies stay.
- **Finish your open Cards, then update Hermes, then Factonio.** Factonio now needs Hermes 1.1.0 or later, and [hides secrets differently](#secrets-are-now-hidden-by-hermes). Hermes v1.1.3 [treats waiting Cards differently](#when-you-update-hermes-to-v113).
- **You can go back until the first change lands.** After that, going back would lose the record of it.

## Before you update

1. Note the version you run now. You need it to go back.

   ```bash
   git -C "${HERMES_HOME:-$HOME/.hermes}/plugins/factonio" rev-parse HEAD
   ```

   **If you use Factonio in a named profile,** the folder is `~/.hermes/profiles/<name>/plugins/factonio`, and every `hermes` command on this page needs `-p <name>`. Update every profile that has its own copy. Note the version of each, because they can differ. Leave out the `factonio` profile of the workers: it only links to yours. All profiles share one history, so you switch once.

2. Finish open work and answer what waits for you. `hermes factonio status` lists the Cards. Put away what you no longer need with `hermes factonio archive <workstream>`.
3. Close Hermes Desktop and stop the gateway with `hermes gateway stop`, so that no old process keeps writing. Do this for every profile that has Factonio.

## Update and switch

1. Update with `hermes plugins update factonio`. In a linked checkout, use `git pull`.
2. Run `hermes factonio ledger switch`. Read what it says will change and what will not carry over, then type the code it shows. Anything else cancels and changes nothing.
3. Run `hermes factonio init --apply-config` to bring the worker profile up to date. Before the switch, this command stops with an error.
4. Start Hermes again with `hermes gateway start` and check it with `hermes factonio doctor`.
5. Approve each project's commands with `hermes factonio harness approve <repo>`.

The switch backs up the old history and every board, and tests that backup, before it changes anything. It prints where it keeps them. If it is interrupted, run it again. If it then names another command, run that one first.

## If the switch refuses

- **A Card is unfinished.** [Go back](#going-back) to finish it, or use `hermes factonio archive <workstream>` to put it away without changing Git. If a worker has stopped but its Card still says running, first run `hermes kanban reclaim <card>` on that board.
- **An older process put `trail.db` back.** Stop that process. Move the file, and any `trail.db-wal`, `trail.db-shm` and `trail.db-journal`, to a folder of your own. Then run the command again.

A missing, empty or damaged `trail.db` does not stop you. The switch keeps a damaged file exactly as it is, with the files beside it, but its list of open work may then be incomplete. If `trail.db` was missing, there is no old history to go back to.

## Going back

You can go back as long as nothing has landed since the switch.

1. Close Hermes Desktop and stop the gateway with `hermes gateway stop`.
2. Return the old history. If this is interrupted, run it again. Skip this step if the switch was refused or you never ran it.

   ```bash
   hermes factonio ledger switch-back
   ```

3. Install the version you noted. For v0.5.2 that is `1dd42ab2001653e820db777133d9358c82c7193e`. Give every profile that has its own copy the version you noted for it. In a linked checkout, use `git switch --detach <old commit>` instead.

   ```bash
   hermes plugins install --force --enable --ref <old commit> https://github.com/omnim-ai/factonio
   ```

4. Start Hermes again with `hermes gateway start` and check it with `hermes factonio doctor`. You do not need to run `init` again.

Going back does not undo Cards or Git.

Hermes now keeps that version: `hermes plugins update` refuses, and a plain reinstall stays on it. To update again, name the new commit:

```bash
git ls-remote https://github.com/omnim-ai/factonio main
hermes plugins install --force --enable --ref <new commit> https://github.com/omnim-ai/factonio
```

## Automatic updates

Hermes updates plugins by itself, but holds this update until you approve it, because it adds a tool. Factonio needs Hermes 1.1.0 or later, so update Hermes first. `hermes --version` shows which one you have.

## When you update Hermes to v1.1.3

Hermes v1.1.3 stops a Card that asked several times and lets only a person move it on. It does not recognize such a Card if an older Hermes already continued it. The Card then goes back to `triage`, and the Inbox shows it without a button.

Finish the Cards that are waiting or running before you update Hermes. If one is stuck afterwards, continue it by hand:

```bash
hermes kanban unblock <Card>
```

Hermes v1.1.3 also starts only one Card at a time in the same folder. Define, Build and Verify Cards have folders of their own and still run side by side. Design Cards work in the folder of the Repository, so they now run one after another, also when they belong to different Workstreams.

## Secrets are now hidden by Hermes

Factonio no longer looks for secrets itself. It uses Hermes's filter, which leaves ordinary sentences alone more often but recognizes fewer secrets than Factonio did before. **A password it misses is saved and shown as typed, and can reach a public pull request.** It misses passwords

- in a list item, a table row or the middle of a sentence, such as `- password: …` or `use the password: … here`,
- in `curl -u name:…`, after `htpasswd -b`, and after `Bearer` without `Authorization:`,
- in a JSON list, in XML, or after a written-out `\n`,
- that are short or ordinary words.

So do not write real credentials into requests, notes or reports. The [threat model](THREAT_MODEL.md#trust-boundaries) has the full list.
