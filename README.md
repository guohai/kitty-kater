# kitty-kater

Automate safe coding-agent approvals across Kitty tabs, upload clipboard files and images with a preview lightbox, and ask a side-pane assistant about any window. Works with local shells, SSH, mosh, and tmux.

## Install

You need Kitty, Python 3.8+, git, and an OpenAI-compatible endpoint with an API key for model-backed features. On macOS, git and Python come with Apple's command line tools (`xcode-select --install`).

```sh
curl -fsSL https://kater.sh/kitty/install.sh | sh
```

The installer puts the code in `~/.kitty-kater` and a `kitty-kater` command in `~/.local/bin`. It never edits your files. Instead it prints what is left to set up, such as:

- the `kitty.conf` lines that turn on remote control and add the shortcuts below
- where to put your model key: `~/.kitty-kater/.env`, with `KTM_API_KEY`, `KTM_BASE_URL`, and `KTM_MODEL` (default `gpt-6.2-sol`)
- how to add `~/.local/bin` to `PATH`

Run `kitty-kater --setup` any time to see what is still missing. Run the same `curl` command again to upgrade. Upgrades keep your `.env`, your `approval-rules.local.md`, and your changes to `config.json`. If a change conflicts with the new version, the installer sets it aside in git and says how to see it.

To choose a version or place, set `KTM_INSTALL_VERSION` (a release tag such as `v0.7.0`, or `main`), `KTM_INSTALL_DIR`, or `KTM_INSTALL_BIN` for the installer. Settings keep their `KTM_` prefix from the project's earlier name, kitty-tab-monitor.

## Quick start

1. Follow the installer's steps. Quit and reopen Kitty after turning on remote control.
2. From a dedicated local Kitty tab, run `kitty-kater --dry-run` to preview approval decisions. Stop with Ctrl+C, then start the monitor:

   ```sh
   kitty-kater --keep-awake --shell-failure-help
   ```

`--keep-awake` prevents system sleep during detected work and for a 10-minute grace period. `--shell-failure-help` opens the [assistant pane](#assistant-pane) with an explanation when a shell command fails. Run one monitor per Kitty socket. Use `KTM_SOCKET` to select a specific socket.

To work on kitty-kater itself, clone the repository and run `./run.sh` from the checkout instead. `./run.sh --setup` prints the `kitty.conf` lines for that checkout.

## macOS shortcuts

`kitty-kater --setup` prints these bindings with the right paths for your install:

- **Ctrl+Option+Cmd+V** uploads clipboard files and images. It needs `clip2png` on `PATH`, or set `KTM_CLIP2PNG`.
- **Ctrl+Option+Cmd+E** opens the assistant pane beside the current window, or moves focus between the pane and that window.
- **Ctrl+Option+Cmd+B** shows or hides the tab bar in the current Kitty window.
- **Ctrl+Option+Cmd+S** saves the current Kitty OS window's tabs to `~/.config/kitty/sessions/kitty-kater.kitty-session`.
- **Ctrl+Option+Cmd+L** restores that saved Kitty session.

On Linux the same bindings use Super in place of Cmd, without the clipboard upload. The save mapping uses Kitty's native `save_as_session` action with a fixed path. It records the current tabs, layouts, working directories, and foreground processes when Kitty shell integration can report them. Kitty's SSH kitten connections can be restored. Existing remote SSH, mosh, or tmux processes must still be available when the session is restored. Press **Ctrl+Cmd+,** in Kitty to reload the bindings.

## Clipboard files and images

Copy one or more regular files in Finder or copy an image. Place the cursor in the agent's draft and press **Ctrl+Option+Cmd+V**. The helper saves each file under `/tmp/ktm_coding_agent/<unique-directory>/` on the target machine and pastes its path at the cursor. Files keep their names and bytes. Images copied as pixels become `snapshot.png`. Zip folders before copying them.

Claude Code on the same Mac attaches the clipboard image on every paste, so a pasted path would add the picture twice. For an image copied as pixels, the helper presses Claude's own **Ctrl+V** instead and checks that exactly one new `[Image #N]` appears. If none appears, it pastes the path as usual. Remote agents, Codex, and copied files always get the path.

The local lightbox previews the batch after the paste. It shows image thumbnails, first PDF pages, text excerpts, ZIP listings, and file details. With `ffmpeg` or `ffprobe` installed locally, it can also show MP4/MOV frames and audio metadata. Use **Up/Down** to page through a large batch and **Enter** to close the lightbox. Press **Enter** again when you're ready to submit the draft.

Clipboard uploads run independently of the monitor and model key. Remote destinations use non-interactive SSH. On Linux, run `python3 ~/.kitty-kater/scripts/copy_clipboard_to_agent.py --window-id 7 --file /path/to/file` from a separate local shell. Use `kitty @ ls` to find the agent's window ID and repeat `--file` for a batch.

If a connection or draft changes during upload, the notification and `~/.local/share/kitty-kater/clipboard-upload.log` report the saved paths. If the helper can't infer a remote destination, set the Kitty window's SSH alias:

```sh
kitty @ set-user-vars --match id:7 ktm_ssh_host=Genie
```

Replace `7` with the target window ID. Put any custom port or identity in the SSH alias.

## Assistant pane

The assistant explains and discusses another Kitty window in a split beside it. It reads that window's screen and keeps its own conversation for each window. It never types into, focuses, or changes the window it reads. An agent running there doesn't see the conversation, which uses none of the agent's context.

By default, the assistant uses the monitor's `KTM_API_KEY`, `KTM_BASE_URL`, and `KTM_MODEL`. To give it a separate endpoint, set its own values in `.env`:

```sh
KTM_ASSISTANT_API_KEY=sk-your-key-here
# Optional; the defaults with its own key are shown:
# KTM_ASSISTANT_BASE_URL=https://api.openai.com/v1
# KTM_ASSISTANT_MODEL=gpt-6.2-sol
```

The assistant uses a key only with its own address. Its own key goes to `KTM_ASSISTANT_BASE_URL` or OpenAI, never to the monitor's gateway. The monitor's key never goes to a different `KTM_ASSISTANT_BASE_URL`. `KTM_ASSISTANT_MODEL` overrides the model in both cases. Without a usable key, the pane shows how to set one and automatic failure help is paused.

**Ctrl+Option+Cmd+E** opens the pane and moves focus into it. In a shell, the pane explains the last completed command and its full available output, with a short fix for straightforward errors. In an agent or any other program, it summarizes the visible screen. Press the shortcut in the pane to return focus to the window it reads. A click works too.

Answers lead with what matters: the task, its results, errors and their causes, and anything waiting for you. They stay short when little matters and say more when more does. Agent modes, key hints, the agent's progress and timing lines, and tmux's status line come up only when you ask about them, and answers skip what you can read at a glance. The agent's input box is never sent, because it can hold a placeholder or the agent's guess at the next step.

**Automatic help** runs with `--shell-failure-help`. One second after a shell command fails in the focused window, the pane opens beside it with an explanation and a fix. Focus stays in the shell. If the model is unavailable, common errors get a local hint. Automatic help skips coding-agent screens and ambiguous splits.

In the pane:

- **Enter** sends a question. **Shift+Enter** or **Ctrl+J** adds a line, and pasted text stays in the draft until you press Enter.
- **Esc** closes the pane. **Ctrl+C** stops an answer or clears the draft. **Up/Down** recall earlier questions.
- `/more [question]` adds 200 earlier lines of output. Repeat it for more. The pane reads tmux history for local panes, and for remote panes behind SSH or mosh through non-interactive SSH. Otherwise it reads Kitty's scrollback. A mosh session without tmux keeps no history: scroll that window up to show the output, then ask again.
- `/lang <language>` sets the answer language. `/lang auto` restores the default, which follows the language of your latest message.
- `/clear` forgets the window's conversation. `/help` lists these commands.

### Web search and pages

The assistant can search the web and read public pages when the screen isn't enough, such as for documentation or the known causes of an error. It searches through your own [SearXNG](https://docs.searxng.org/) instance, which needs no API key. Enable JSON output in its `settings.yml`, and turn off its rate limiter for a private instance:

```yaml
search:
  formats: [html, json]
server:
  limiter: false
```

Then point the assistant at it in `.env`:

```sh
KTM_SEARCH_URL=http://your-searxng-host:8888
```

SearXNG returns titles, links, and short snippets, not whole pages, so the assistant opens the pages it needs. Wikipedia, Wikidata, and OpenStreetMap stay off in SearXNG until you give it a contact address (`general.contact_url`, or `SEARXNG_CONTACT_URL` in its Docker image), which it sends to them with each request. With Wikipedia on, the assistant gets its summary ahead of the other results.

The pane shows each search and page it reads. Queries and page addresses leave your machine, so the assistant uses generic terms such as error text and tool names, and refuses any query that contains a secret. It reads only public addresses, never private or local ones. Keep the SearXNG instance on a private network: it sees every query. To serve it only on a VPN address, such as NetBird's or Tailscale's, let SearXNG bind that address itself (host networking, with `GRANIAN_HOST` in its Docker image) instead of publishing a Docker port on it. Docker won't start a container whose published port names an address that isn't up yet, as at boot before the VPN connects.

Ask for a page or document, and the assistant writes it as Markdown and opens it in your browser through [atem](https://github.com/Agora-Build/Atem)'s file server. Install and configure atem on the machine that runs Kitty (`npm install -g @agora-build/atem`). The pane finds it on PATH or in the usual install directories; set `KTM_ATEM_BIN` if it lives elsewhere. Without atem, the pane saves the page and shows where it is, with the command to install atem. atem may also publish the folder on your LAN and through ngrok or a custom domain, each link guarded by an access token, so the pane stops its server when it closes. Your browser may warn about atem's self-signed certificate on `localhost`.

### Layout and storage

When the pane opens in a tab that uses another layout, the tab switches to `splits`. It returns to its previous layout when the pane closes. The pane masks common secret formats, such as API tokens, private keys, and `PASSWORD=` values, before screen text leaves your machine. Conversations and pages stay in `~/.local/share/kitty-kater/assistant/` for 7 days. Remote output and exit codes are limited to what Kitty and tmux can see.

## Approval controls

The monitor can type replies into live terminals, including background tabs. Use `window_title_include` in `~/.kitty-kater/config.json` to restrict it to specific tabs, and start with `--dry-run` to check its decisions. The configured model receives the relevant visible prompt and basic tab and workspace context. Secret prompts and unfinished human prerequisites are held for review.

### Add personal approval rules

1. Create or open `approval-rules.local.md` beside `config.json`. If you start the monitor with `--config /path/to/custom.json`, put the rules file beside `custom.json`.
2. Write one `rule_id: value` line for each bundled rule you want to tighten. Add Markdown bullets for restrictions specific to your workflow. This example allows one-time approvals and requires manual review for test database changes and deployments.

   ```text
   approval.preference: one_time
   approval.test_database: manual_review

   - Require human review before running a deployment command.
   ```

3. Stop the running monitor and start it with `kitty-kater --dry-run`. Check a matching prompt for the expected approval or hold in the monitor log. When you're satisfied, stop the dry run and restart with your usual flags. The monitor loads rules at startup.

| Rule ID | Accepted value | Effect |
| --- | --- | --- |
| `approval.preference` | `one_time` | Allow safe one-time approvals. Hold menus that only offer persistent permission or auto mode. |
| `approval.preference` | `manual_review` | Require review for every approval or continuation. |
| `approval.workspace_edits` | `manual_review` | Require review for workspace file edits. |
| `approval.test_database` | `manual_review` | Require review for local test database resets and cleanup. |
| `approval.claude_job_artifacts` | `manual_review` | Require review for writes to Claude job artifacts. |
| `approval.temporary_artifacts` | `manual_review` | Require review for temporary artifact writes and cleanup. |
| `approval.process_stop` | `manual_review` | Require review for stopping processes. |
| `approval.user_service_restart` | `manual_review` | Require review for restarting a user-scoped service. |

The monitor replaces the matching [bundled rule](kitty_kater/approval-rules.md) before sending the effective policy to the model. Each ID can appear once. An unknown ID or invalid value is reported in the monitor log and blocks the model request. Markdown bullets add restrictions alongside the effective rules and external prerequisites.

For a user's personal rule, edit `approval-rules.local.md`. Git ignores this file, and upgrades keep it. Edit the bundled policy to change the defaults for everyone. The configured model receives the personal rules, so keep credentials out of the file. If you use a custom `system_prompt`, include `{approval_rules}` where the merged rules should appear.

### Retries and logs

Retryable agent capacity errors can trigger retries after 5, 10, and 30 minutes when the input is clear. The monitor logs decisions in `~/.local/share/kitty-kater/monitor.log`.

Run `kitty-kater --help` for configuration options.
