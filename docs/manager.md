# The manager page

The page at `http://<the box's address>:8080/`. See the
[README](../README.md#quick-start) for the first start.

## Signing in

- **Claude Code:** open the link, then paste the code Claude shows into opsbox.
  Then answer its two questions in the **Claude Code** console: trust
  `~/workspace`, and enable Remote Control.
- **Codex:** enable device code sign-in in ChatGPT, under **Settings → Security**
  (it may be listed with Excel, PowerPoint and Word, and a managed workspace may
  need its admin to do it). Open the OpenAI link, enter the code, then choose
  **Finish signing in**. To connect a client, use **Pair device** in the **Codex**
  console and enter the code in ChatGPT's manual pairing screen, if your app has
  one. Headless mobile pairing through the Codex CLI is experimental.
- **Adding Codex to a Claude-only box:** use **Set up Codex** in the Claude account
  panel. Open shells close, and other browsers must sign in to both services.

Codex's sandbox needs a host and Docker security profile that let Bubblewrap
create an unprivileged user namespace. Legacy Landlock is not a substitute.

## Who can use the page

Opsbox has no accounts of its own. It pins the first verified identity for each
provider, including its organization or workspace, and every later browser must
prove the same ones: both, when both are configured.

- **Browsers** lists the signed-in browsers. **Sign out** ends one's session,
  shell and consoles; **Sign out all** does it for every browser. The box stays
  signed in to its providers. A session otherwise lasts 30 days.
- **Signing a provider out** ends every browser's session and shell. The other
  provider stays connected.
- **To change a pinned account,** sign out of that provider, stop the container,
  and delete its owner record: `~/.config/opsbox/manager/owner` for Claude,
  `~/.config/opsbox/manager/codex-owner` for Codex. Start it again and sign in with
  the new account, on a trusted network.

The page answers only to IP addresses, `localhost` and the names in
`manager.hosts`, which stops DNS rebinding.

## Consoles

Each provider has a tab with Start, Stop and Restart. Its mark shows the service's
state: ● running, ◐ connecting, ? waiting for you, ! restarting soon after a
failure, ■ stopped, ○ not signed in.

**Shell** is Bash in `~/workspace`. It survives a page reload, and closes after 12
hours unviewed with nothing running. Restart replaces only this browser's shell.
Its output stays out of `docker logs`.

On a phone, tap the console to type. **Paste** and **Copy** open a box of plain
text, for when the phone can't paste into a terminal or select its text.

## Conversations

**Manage active conversations** lists every conversation running now, whether it
began on the page, in the app or in a shell. Older ones are under **Show past
conversations**. The box starts folded; the arrow by its heading opens it.

### Claude Code

- **Open** puts a conversation back in the Claude app with its history. The first
  time, it's a new entry there, and any earlier entry stays offline. It stays open,
  through restarts too, until you close it on the page or `/exit` it in the app.
- **In the app** or **In a shell** marks a conversation already running there. It
  has no buttons, because it isn't opened twice.
- **Console** adds a tab for a conversation you opened here: ◐ working, ● ready,
  ? waiting for you, $ running a shell command. Closing the tab leaves the
  conversation open.
- **Titles** are the name you gave it (`/rename`, or a rename in claude.ai), then
  Claude's own title, then your first prompt. The app's automatic titles never
  reach the box, so a conversation begun there shows your first prompt.

After an outage of under four hours, Remote Control reconnects its own sessions.
After a longer one they drop out of the app, so the manager reopens the
conversations it was serving, each as a new entry with its history.

### Codex

- The list comes from Codex's daemon, so it needs Codex Remote Control running.
  **Archive** moves a conversation to Codex's archive, where it's kept.
- **Console** opens Codex's own terminal on the same conversation the ChatGPT app
  shows: ◐ working, ● ready, ? waiting for you, ! stopped by an error. Each browser
  gets its own. It closes after an hour unviewed and reopens when you return; after
  `/exit`, Enter opens it again.
- If Codex says it can't use the background server, close the tab. Running without
  it would make a second copy of the conversation.

## Keys and settings

- **Upload files:** files or a whole folder, to anywhere under `~`, up to 1,000 at
  a time and 1 MiB each ([the limit can be raised](configuration.md#settings)).
  The page shows only their path, size and date. Empty folders are skipped.

  | Credential | Goes to |
  | --- | --- |
  | kubeconfig | `~/.kube/config` |
  | talosconfig | `~/.talos/config` |
  | gh | `~/.config/gh/hosts.yml` |
  | Terraform | `~/.terraform.d/credentials.tfrc.json` |

- **Environment:** applies the next time a provider or shell starts. A hidden value
  is never sent to a browser again, and names that look secret, like `GH_TOKEN`,
  hide themselves. Settings that change what runs, whom tools trust or where they
  send things are refused: `PATH`, editors, proxies, certificates, most of `GIT_*`
  and the like. Set those in the container's environment or
  [`config.yaml`](configuration.md). The list can't be complete.
- **SSH key:** generated on the box. Only its public half is shown.

Claude Code keeps its sign-in and settings in `~/.claude` and `~/.claude.json`, and
Codex in `~/.codex`. Both run as the same user with the same keys and repositories,
so use separate Git worktrees when they edit one repository at once.

## Without the page

For Claude Code alone, set the container's command to `remote-control --spawn
same-dir`, with `tty` and `stdin_open` on. Sign in with `docker exec -it opsbox
claude auth login`, then answer its questions through `docker attach opsbox`,
detaching with Ctrl-P Ctrl-Q.
