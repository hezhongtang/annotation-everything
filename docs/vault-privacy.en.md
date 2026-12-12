# The vault and private reviews

[中文](vault-privacy.zh-CN.md)

The vault is the only encrypted container on this machine. It holds reviews that involve private material. This page is for reviewers. It covers what the vault protects, what it does not protect, what a forgotten password means, and which platforms are supported. Read “What is not protected” and “Forgotten password” before you create a vault.

A review stored in the vault is a private review. Its review directory and original material are both inside the vault. The vault uses a macOS volume encrypted with AES-256. [ADR 0010](adr/0010-vault-as-os-encrypted-volume.md) (in Chinese) explains the choice.

## What is protected

While the vault is locked, the following exist on disk only as ciphertext:

- Original material, review pages, annotations, batches, analyses, and processing records of private reviews.
- Review names, titles, paths, review IDs, and the number of private reviews.
- Server logs and temporary files from conversion and rendering. The temporary area is cleared on every unlock and lock.

While the vault is locked, other places keep only information unrelated to review content:

- The review ledger records the port range reserved for the vault and no private review.
- The review overview shows only “Vault · Locked”, not how many reviews are inside.
- The machine still shows that a vault exists, how much disk space it uses, and the auto-lock timeout.

While the vault is unlocked, private review pages leave no content in the browser:

- They do not read or write localStorage or sessionStorage, and responses are not stored in the browser cache.
- The tab title is always “Private review”, so review names stay out of the browsing history.
- Undelivered annotations and drafts are kept in memory only, with a warning before the page closes. Once you confirm closing, they cannot be recovered.
- Opening a review page file directly shows only a notice. Use the local service instead.

The reviewer enters the password on the overview home or in a terminal. It is passed to the system tool in memory only. It is never written to logs, files, command arguments, or the keychain, and never goes through the agent.

## What is not protected

- **Content sent to the model provider.** While the vault is unlocked, a receiving session can read private reviews in plaintext, and the content is sent to the model provider.
- **Agent host session history.** Session history kept by tools such as Claude Code or Codex is outside the vault.
- **Local access while unlocked.** Other programs and accounts with access can read the plaintext while the vault is unlocked. Lock the vault before you leave the computer. Sleep and screen lock do not lock it.
- **Traces left by external programs.** Word, PowerPoint, WPS, media players, and Finder previews may leave copies or records outside the vault when they open files in it.
- **Content you take out.** Anything exported, downloaded, copied to the clipboard, or moved out of the vault is plaintext.
- **Copies that existed before a move in.** Backups, cloud sync, version history, and browser data for the old address are not removed. The vault does not guarantee secure erasure of data left on an SSD.

## Limits of private reviews

| Item | Private reviews |
|---|---|
| HTML, DOCX, PPTX, and local MP4 reviews | Available |
| Native Word review (the Word pane and `--open-word`) | Unavailable. Use the browser review page |
| Linking a Remotion / HyperFrames source project or rendering with its engine | Unavailable. Register an existing MP4 cut directly |
| Dedicated ports | Assigned from 32 ports reserved for the vault. When they run out, move out or remove private reviews you no longer need |
| Revisions | Only the original material inside the vault is edited. Originals outside the vault stay unchanged |
| Capacity | The encrypted volume holds up to 20 GB. Disk usage grows with its content |

## Daily use

Run these commands from the repository root. `create`, `unlock`, `passwd`, `destroy`, and `move-out` must be run by the reviewer in an interactive terminal.

| Command | What it does |
|---|---|
| `python3 ae.py vault create` | Read the notice, type `yes` to confirm, then enter the password twice. The new vault starts locked. A machine can have only one vault |
| `python3 ae.py vault unlock` | Enter the password to unlock. You can also unlock on the overview home (`serve.py overview`) |
| `python3 ae.py vault lock` | Stop every running private review, then lock |
| `python3 ae.py vault status [--json]` | Show whether the vault exists and is unlocked, the auto-lock timeout, and the daemon state |
| `python3 ae.py vault config [--idle-timeout MINUTES] [--json]` | Show or set the idle auto-lock timeout, from 1 to 10080 minutes. The default is 30 minutes |
| `python3 ae.py vault passwd` | Change the password. Lock the vault first |
| `python3 ae.py vault move-in <review>` | Move an ordinary review into the vault |
| `python3 ae.py vault move-out <review> --to <directory>` | Move a private review out of the vault, with two confirmations |
| `python3 ae.py vault destroy` | Permanently delete the vault and everything in it. Lock the vault first, then type the confirmation phrase |

**Create a private review**: unlock the vault, then point `--out` of `build_viewer.py` to a directory inside it (by default, a new directory under `~/.annotation-everything/mount.noindex/`). Original material outside the vault is copied in first, and the command lists the originals you can delete.

**Auto-lock**: the vault locks itself after the configured time without annotation writes or agent work. Locking is postponed while a receiving session is processing a batch.

**Could not lock the vault**: this appears when a private review has not fully stopped or a program still uses a file in the vault. The command lists the reasons, and the vault stays unlocked. Resolve the listed reviews, close programs that use the files, then lock again.

## Moving in and out

Either move requires an unlocked vault and a stopped review. The review ID, annotations, batches, analyses, and processing records stay the same, and a new dedicated port is assigned. The size and hash of every copied file are checked. If a check or the registration fails, the previous state is restored. The overview home offers the same actions.

Older pages may still save drafts in the browser. If a page does not support private reviews, run `python3 "$S/build_viewer.py" --rebuild <review-directory>` before moving it into the vault. Here `$S` is the skill's `scripts` directory.

**Move into the vault**:

- The review directory and original material are copied into the vault. After the check, the review directory outside the vault is deleted.
- Original material outside the vault is not deleted. After you check the copies, you decide whether to delete it.
- The browser may still hold annotations for the old address. Clear the site data for that address in the browser settings.

**Move out of the vault**:

- The target must be a new or empty directory with an existing parent, outside the vault and `AE_HOME`.
- Original material goes to `materials/` in the target directory. Material and annotations are then saved as plaintext.
- Outside the review directory, only the report, referenced assets, verification record and speaker notes travel with the review. After a successful move, AE removes the review copy from the vault. It keeps originals whose ownership is uncertain, shared material and folders where other files have been added.

**Reviews that cannot be moved**:

- The review directory also holds a git repository, another review, material that another review uses, or a symbolic link.
- A video review linked to a source project cannot be moved in. You can start a new review inside the vault from the MP4 cut.

**What to check after a move**:

- If anything changes while files are being copied, the move is cancelled and the previous state is restored. Files changed or added after the copy are not deleted. They stay in the old location, and the command and the overview home list each one.
- A power failure or a killed process can leave plaintext outside the vault. After the next unlock, `vault unlock` and `vault status` list these directories until you delete them.
- Only file contents, permissions, and modification times are kept. Extended attributes such as Finder tags and comments are not copied.

## Forgotten password

If you forget the password, the vault’s contents cannot be recovered. There is no recovery key, and the password is not stored in the keychain or anywhere else. Keep it in a password manager you trust.

A wrong password shows only “Incorrect password”. After repeated failures on the overview home, the waiting time before each retry grows.

## Platform support

The first version supports macOS only. On Linux and Windows, `ae.py vault` reports that the vault is unsupported and exits with a non-zero status. It never falls back to plaintext.

`ae.py doctor` checks the vault, for example an unlocked vault without a running auto-lock daemon or a leftover mount directory, and prints repair commands. When a vault exists, `ae.py uninstall --purge` refuses to run. Move the locked vault elsewhere or run `ae.py vault destroy` first.
