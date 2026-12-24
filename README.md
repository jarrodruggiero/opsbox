<img src="assets/icon.png" alt="" width="64" align="right">

# opsbox

A container image for [Claude Code Remote Control](https://code.claude.com/docs/en/remote-control)
and [Codex Remote Control](https://learn.chatgpt.com/docs/developer-commands?surface=cli#codex-remote-control)
with a homelab operations toolchain. Run either service or both. Coding sessions
use the kubeconfig, talosconfig, SSH keys and repositories on the box.

Unofficial. No affiliation with Anthropic or OpenAI.

## What's in it

| Tool | Where it comes from | How it stays current |
| --- | --- | --- |
| kubectl, talosctl, Terraform, TFLint, terraform-docs, uv, Node.js and npm, the Docker CLI with buildx and compose, cilium-cli, restic, ShellCheck, mise | Each project's own image, pinned by digest | Dependabot pull requests |
| Claude Code (latest channel), gh | The vendor's signed apt repository | Every build: weekly in `:dev`, and each release |
| Codex | The official, checksummed Linux package for each architecture | Update the version and checksums in the Dockerfile |
| Helm 4 | The official tarball from get.helm.sh, checked against its maintainers' signature | Every build: weekly in `:dev`, and each release |
| git, ssh, curl, jq, make, Python 3 with PyYAML, psql, sqlite3, tmux, ripgrep, dig, ping, nc, rsync and GNU coreutils | Debian 13 (trixie) | Every build, Debian security fixes included: weekly in `:dev`, and each release |

`docker run --rm ghcr.io/jarrodruggiero/opsbox opsbox-versions` lists the exact
versions in an image. Every release also attaches that list, for each
architecture, as `versions-amd64.txt` and `versions-arm64.txt`.

A tool only some boxes need stays out of the image. List it under
[`tools`](#extra-tools) and the box installs it for itself.

There is no Docker engine, no sudo, no setuid binary and no root at run time.
Everything runs as `opsbox` (uid 1000), which can write only to its home and
the temporary directories. Its home, and what its sessions and shells write,
are private to it.

## Running it

[`compose.yaml`](compose.yaml) is a complete example. After the first start,
open the manager page at `http://<the box's address>:8080/`:

1. **Get started.** Choose Claude Code, Codex, or both. The manager saves
   the choice in `~/.config/opsbox/config.yaml`.
2. **Sign in to the selected services.** For Claude Code, open the Claude link
   and paste the code Claude shows back into opsbox. Remote Control requires
   a Claude account and an eligible plan. Before your first Codex sign-in, go to
   **Settings → Security** in ChatGPT and enable device code sign-in. The setting
   may list Codex, Excel, PowerPoint, and Word together. A managed workspace may
   require its admin to enable device code sign-in. In opsbox, open the OpenAI
   link, enter the device code there, then return and choose **Finish signing
   in**. With both providers, complete both sign-ins to open the manager.
3. **Connect your clients.** Claude Code asks you to trust `~/workspace` and
   enable Remote Control. Answer in the **Claude Code** console.
   The box then appears in the Claude app and at claude.ai/code. For Codex,
   use **Pair device** in the **Codex** console, then enter the
   code in ChatGPT's manual pairing screen if your app offers it. **Dismiss**
   clears the code from the page. Headless
   mobile pairing via the Codex CLI is experimental.

Codex's Linux sandbox needs a container host and Docker security profile that
allow Bubblewrap to create an unprivileged user namespace. If your Docker host
blocks that operation, run opsbox on a host that supports it. Legacy Landlock
does not provide the app-server socket isolation required by this policy.

An existing Claude-only installation keeps its owner and browser sessions.
Use **Set up Codex** in the Claude account panel to add Codex. The browser
completing setup stays signed in. Existing shells close and other browsers must
sign in to both services.

**The console** shows the configured provider tabs and **Shell**. Each provider's
Start, Stop, and Restart controls affect its own service, and its tab's mark
shows that service's state: ● running, ◐ connecting, ? waiting for you,
! restarting soon after a failure, ■ stopped, or ○ not signed in. **Shell** opens Bash as
`opsbox` in `~/workspace`. Its Restart button replaces only this browser's shell
with a fresh one. Shells survive a page reload and close after 12 hours
unviewed with nothing running. Shell output stays out of `docker logs`.
The Claude Code tab streams the CLI's terminal, including its session display.
The Codex tab shows the daemon's connection and retry messages. The manager
retries remote connections after failures. On a phone, tap the console to type.
**Paste** and **Copy** open a box of plain text, for when a phone can't paste
into a terminal or select its text.

**Manage active conversations** has a tab for each provider. Each tab lists
the open conversations first: every one running now, whether you opened it here,
began it in the app or started it in a shell. The rest are under **Show past
conversations**, newest first. The list is current when the page loads, and an
open page follows it within a few seconds. The box is folded each time you open
opsbox, and the arrow by the heading unfolds it. The page remembers the tab in this
browser.

- **Claude Code:** Open puts a conversation back in the Claude app with its
  history. The manager runs `claude --resume <id> --remote-control=<title>` for
  it, so in the app it carries the title the page shows. The first time, it's a
  new entry there, and the app's earlier entry for it, if there is one, stays
  offline. It stays open, through restarts too, until you close it on the page
  or `/exit` it in the app. A conversation already running under Remote Control
  or in a shell isn't opened twice, so it's listed with where it's running (**In
  the app** or **In a shell**) and no buttons.
- **Claude Code consoles:** Console on a conversation you opened here adds a tab
  for it beside Shell. The tab's mark shows what the session is doing: ◐ working,
  ● ready, ? waiting for you, $ running a shell command. Hover for the whole
  title. Close tab removes only the tab; the conversation stays open. The page
  remembers the tabs in this browser.
- **Claude Code titles:** a conversation's title is the name you gave it
  (`/rename`, or a rename in claude.ai, which Claude Code copies to the box),
  then Claude's own title, then your first prompt. The app's automatic titles
  stay on Anthropic's servers, so a conversation the app started shows your
  first prompt. Your last prompt is the line underneath.
- **Codex:** lists Codex's conversations while Codex Remote Control is running,
  from its daemon. Open ones are those the daemon has loaded. Archive moves a
  conversation to Codex's archive, where it's kept.
- **Codex consoles:** Console on any Codex conversation adds a tab running
  Codex's own terminal, attached to the Remote Control daemon
  (`codex resume --remote unix:// --no-alt-screen <id>`). It's the same
  conversation the ChatGPT app shows, and opening one at rest loads it there.
  Each browser gets its own. Close tab ends it, and Codex keeps the
  conversation. One nobody has viewed for an hour is closed, and a new one
  opens when its tab is next shown. After `/exit`, Enter opens it again. The
  tab's mark shows ◐ working, ● ready, ? waiting for you, or ! stopped by an
  error. If Codex says it can't use the background server, close the tab
  rather than run without it: that would be a second copy of the
  conversation beside the app's.

**After a long outage.** Restarted within four hours, Remote Control reconnects
its own sessions. After that it starts afresh, and they drop out of the app. So
every few minutes the manager notes which conversations Remote Control is
serving, and when it starts after a longer outage it opens those itself. Each
comes back as a new entry in the app, with its history; the old entry stays,
offline.

### Configuration file

The wizard creates or updates `~/.config/opsbox/config.yaml` inside the Home
volume. Use [the example](config.yaml) to set the mode, working directory,
manager port and host names, upload limit, environment defaults, and
[extra tools](#extra-tools). Setting `mode` in
advance skips the provider selection step. Opsbox still asks for the selected
providers' sign-ins.

`OPSBOX_CONFIG` selects another file. `OPSBOX_MODE`, `OPSBOX_WORKDIR`,
`OPSBOX_MANAGER_PORT`, `OPSBOX_MANAGER_HOSTS`, and `OPSBOX_MAX_FILE_SIZE_BYTES`
override their YAML settings.
Variables in YAML's `environment` are defaults for both providers and Shell.
Container environment variables override those defaults, and values saved on
the Environment page apply last. Restart the container after editing YAML.
Mount the config directory writable if the wizard should update it. For a
read-only config, set `mode` before starting.

### Extra tools

List the tools this box needs beyond the image's under `tools` in
`config.yaml`, then restart the container:

```yaml
tools:
  go: "1.27.4"
  actionlint: "1.7.7"
  "go:golang.org/x/vuln/cmd/govulncheck": "1.9.0"
```

- **Names** are [mise's](https://mise.jdx.dev/registry.html): `mise registry`
  lists the short ones, and `go:`, `npm:`, `pypi:`, `aqua:` and `github:` reach
  the rest. A `go:` tool is built on the box, so list `go` as well. Tools that
  need Debian packages, such as a browser, can't be installed this way.
- **Versions** need quotes: YAML reads an unquoted `1.30` as `1.3`. Give exact
  ones. Dependabot doesn't update them.
- **A git commit** can stand in for the version, as in a pinned GitHub Action. A
  release's tag can be moved to other code; a commit can't. Give all 40
  characters, with the release in a comment:

  ```yaml
  tools:
    go: "1.27.4"
    "go:golang.org/x/vuln/cmd/govulncheck": "e672cbe8fbc8c76e28fcb6db0efd9ce354e0dac5"  # v1.9.0
    "pypi:git+https://github.com/newren/git-filter-repo.git": "6f79afc8c90c592a3052e6cc53c2ca8907515bca"  # v2.47.0
  ```

  This works for tools built from source: `go:` ones, and Python ones named
  `pypi:git+https://…`. Plain names, `aqua:` and `github:` mostly download a
  release already built, which a commit can't pick out, so give those a version.
  A commit fixes the tool's own code, not the Python packages it depends on.
- **Installing** happens in the background at each start, so the page and Remote
  Control don't wait. The first time can take minutes. The Claude Code console
  and `docker logs` say what was installed and what failed; a tool that fails
  doesn't stop the others, and the next start tries it again. If an older
  version of it is installed, that stays in use meanwhile.
- **They live in Home**, so a new image keeps them, and starting with everything
  already installed needs no network.
- **A tool the image has too** (`kubectl: "1.37.4"`, say, to stay within a
  version of your cluster) replaces the image's in sessions and shells. A
  repository's own [pins](#pinned-tool-versions-in-a-repository) win over both.
- **In a repository with pins nobody has trusted**, extra tools refuse to run,
  even ones it doesn't pin, until you run `mise trust` there. So a `kubectl`
  listed here stops working in such a repository, where the image's would run.
- **To change a version**, edit `config.yaml`: `mise use -g` on a tool listed
  there is undone at the next start.
- **Removing a line** stops the box using the tool at the next start. `mise
  uninstall <name>@<version>` frees the space.

**Who can use the page.** Opsbox has no accounts of its own. It pins the
first verified identity for each provider, including the selected organization
or workspace, and later browsers must prove the same identities. Finish setup
promptly on a trusted network. When both providers are configured, one login
alone gives no access. Signing either provider out in the manager revokes the
browser sessions and closes their shells. The other provider stays connected.
The **Browsers** panel lists each browser signed in to the page and when it
signed in. **Sign out** ends one browser's session and closes its shell and
consoles; **Sign out all** does that for every browser. Either way the box stays
signed in to its providers. A browser's session otherwise lasts 30 days.
To change a pinned account, sign out of that provider, stop the container, and
remove its owner record from the home volume. Claude uses
`~/.config/opsbox/manager/owner` and Codex uses
`~/.config/opsbox/manager/codex-owner`. Restart and sign in with the new account
on a trusted network.

**A signed-in browser is the box's own user:** it can open a shell and read every
key. The page is plain HTTP, so the sign-in code and the browser's session cross
the network unencrypted: fine on a trusted LAN; anywhere else, put HTTPS in front
of it and limit who can reach port 8080. It answers only to IP addresses and to
the names in `OPSBOX_MANAGER_HOSTS` (comma-separated), which stops DNS rebinding.

**Without the page:** set the container's command to `remote-control --spawn
same-dir`, as before the manager. Then sign in with `docker exec -it opsbox
claude auth login`, and answer its questions with `docker attach opsbox` (it
needs `tty` and `stdin_open`), detaching with Ctrl-P Ctrl-Q.

**Trusting `~/workspace` trusts everything under it.** Claude Code carries a
directory's trust down to every directory inside it, so a repository cloned
there can run its own hooks and settings (`.claude/settings.json`) with all
your keys, without asking. Keep `~/workspace` for repositories you control.
Clone anything else, such as someone else's project or a pull request from a
fork, outside it, in `~/untrusted` say, where Claude Code asks first.

### On Unraid

The template is `unraid/opsbox.xml`. Its home is a folder inside a share of
its own with SMB and NFS export off, owned by 1000:1000 rather than Unraid's
usual 99:100, because NFS squash makes every client own 99:100 files and SMB
shares often force root, exposing keys to the LAN. It's a folder in the share,
not the share itself, because Unraid gives every share's top folder to 99:100
with mode 0777 each time the array starts. Give it its own address on br0 so
firewall rules can name it. Never map the Docker socket.

### Your keys

Everything personal lives in the volume at `/home/opsbox`, and none of it is
in the image. The manager page puts things there three ways:

- **Upload files:** choose files or a whole folder and say where they go, under
  `~`. A kubeconfig goes to `~/.kube/config`, a talosconfig to `~/.talos/config`,
  gh's to `~/.config/gh/hosts.yml`, Terraform's to
  `~/.terraform.d/credentials.tfrc.json`. A folder keeps its name and the
  structure of its files, though not its empty folders, up to 1,000 files at a
  time. Files are private to the box's user. The upload limit defaults to
  1 MiB per file, and the page shows only their path, size and date.
- **Environment:** settings apply the next time Remote Control or a
  shell starts. Hide a value and it's never sent to a browser again (names that
  look secret, like `GH_TOKEN`, hide themselves, and a hidden one stays hidden
  until you remove it). The page and the provisioning API refuse settings known
  to change what runs, whom tools trust or where they send things: `PATH`,
  editors and pagers, shell prompts, `MAKEFLAGS`, proxies, certificates,
  `GIT_*` apart from the author and committer names and emails, and the like.
  No such list is complete. Set those in the container's environment or
  `config.yaml`, which only refuse what would take the box's sign-ins away. A
  setting saved before it was refused is listed as not applied, so you can
  remove it.
- **SSH key:** generated on the box, with only its public half shown.

Claude Code stores its sign-in and settings under `~/.claude` and
`~/.claude.json`. Codex stores its sign-in, settings and runtime state under
`~/.codex`. Both providers run as the same user and can reach the box's keys
and repositories. Use separate Git worktrees for concurrent edits to a repo.

The volume must be owned by uid 1000: `mkdir -m 0700 home && sudo chown
1000:1000 home`. On every start the entrypoint takes away other users' access
to it too, whatever mode it was created with. Back it up, and protect it like
the keys it holds.

Give the box the narrowest credentials that do the job. Anything that can read
your kubeconfig can do what your kubeconfig can do, and Claude can read it.

### Provisioning API

The manager can provision its files, environment, and SSH key over HTTP. Set
`api.token_file` in YAML or `OPSBOX_API_TOKEN_FILE` to an absolute path on the
box, then restart it. Set the file to mode `0600` and make it readable by the
opsbox user. It must contain a single random bearer token: 43 to 256 letters,
digits, `-`, `.`, `_`, `~`, `+` or `/`, with up to two `=` at the end, and not
one character repeated. `openssl rand -hex 32` makes one. A read-only secret
mount works well. With no token file configured, the API is off.

Send `Authorization: Bearer <token>` on each request. The API works before
interactive setup, so automation can prepare a fresh box. It uses the
manager's host allowlist and accepts direct requests from loopback. For network
access, put HTTPS in front of opsbox and set `api.trusted_tls_proxy` or
`OPSBOX_API_TRUSTED_TLS_PROXY` to the proxy's IP as seen by opsbox. An ingress
that runs on several nodes connects from each, so list each node's address
(comma-separated in the variable). Addresses only, not a range: anything in a
range could claim it came over HTTPS. A node's address also covers whatever
else on that node reaches opsbox from it, such as other pods. Configure the
proxy to overwrite `X-Forwarded-Proto` with `https` for requests served over TLS
and keep the plain HTTP backend private.

Treat the token like an opsbox administrator credential because it can replace
credentials used by future sessions. Browser and provider sign-out leave the
token active. To rotate it without a restart, mount the secret directory and
atomically replace the token file inside it.

| Resource | URL | PUT body | GET and PUT response |
| --- | --- | --- | --- |
| Upload limit | `/api/v1/limits` | GET only | `max_file_size_bytes` |
| File | `/api/v1/files/<path>` | Raw bytes, `application/octet-stream` | `path`, `size`, `revision` |
| Environment variable | `/api/v1/environment/<name>` | JSON such as `{"value":"Australia/Melbourne","hidden":false}` | `name`, `hidden`, `revision` |
| SSH key | `/api/v1/ssh-key` | Empty | `public_key`, `fingerprint` |

The API can provision `.kube/config`, `.talos/config`,
`.terraform.d/credentials.tfrc.json`, and `.config/local-llm/key`. Use static
Kubernetes credentials and Terraform token entries. The signed-in manager
supports general file uploads.
Both enforce `manager.max_file_size_bytes` per upload, which defaults to
1 MiB (1,048,576 bytes) and can be raised to 64 MiB. Set it in YAML or with
`OPSBOX_MAX_FILE_SIZE_BYTES`, then restart opsbox. The limits endpoint reports
the active value. The API returns HTTP 413 for oversized uploads. Existing
files remain manageable after the limit is lowered.
Files keep mode `0600`, and the file endpoint removes only managed uploads.
Environment changes apply the next time a shell or provider starts. Names
that look like credentials are hidden automatically. A hidden variable stays
hidden until it is deleted.

GET returns `404` for a missing resource. PUT is safe to retry. In particular,
PUT on the SSH key creates an Ed25519 key only when there is no key. DELETE
returns `204` even if the resource is already absent. The SSH endpoint returns
only the public key and its OpenSSH SHA-256 fingerprint. The API returns opaque
revisions for files and environment variables so clients can detect drift
without downloading their values.

### Provisioning with Terraform

To set a box up from code rather than from the page, use
[terraform-provider-opsbox](https://github.com/jarrodruggiero/terraform-provider-opsbox),
which drives the provisioning API: `opsbox_file` for the four files above,
`opsbox_environment` for environment settings, and `opsbox_ssh_key` for the
box's key, whose public key another resource can use to let the box in. File
contents and values are write-only arguments, so they never enter Terraform's
plan or state, and the provider detects drift from the API's revisions.
Terraform 1.11 or later is required.

```hcl
terraform {
  required_providers {
    opsbox = { source = "jarrodruggiero/opsbox" }
  }
}

provider "opsbox" {
  endpoint = "https://opsbox.example.com" # the HTTPS proxy opsbox trusts
  # The bearer token comes from OPSBOX_API_TOKEN, or set api_token.
}

resource "opsbox_file" "kubeconfig" {
  path            = ".kube/config"
  content_wo      = var.kubeconfig
  content_version = 1 # raise it to upload new contents
}

resource "opsbox_ssh_key" "box" {}
```

Its README covers every resource and argument, and importing what a box
already has.

### Pinned tool versions in a repository

When a repository pins its tools in `.mise.toml` (Terraform, say), run this
once in it:

    mise trust && mise install

From then on, that repository gets its pinned versions, and everywhere else
gets the baked ones. Until then its pins are ignored for the baked tools (and
[extra tools](#extra-tools) refuse to run there), so do this before running
Terraform in a repository whose CI uses an older version than the image: a
newer Terraform can write state that an older one isn't guaranteed to read.

Trust covers the file's exact contents (the image sets `MISE_PARANOID`). A
mise config can run commands, so when a pull changes it, mise refuses to run
until you've read the change and run `mise trust` again. An untrusted
`.tool-versions` is refused the same way.

### Network

Give the box its own address, and allow outbound traffic only where it needs to
go:

- **Claude Code:** the hosts in [its network
  requirements](https://code.claude.com/docs/en/network-config#network-access-requirements).
  At minimum that's `api.anthropic.com`, `claude.ai`, `claude.com` and
  `platform.claude.com` on 443.
- **Codex:** allow its outbound authentication and [remote connection traffic](https://learn.chatgpt.com/docs/remote-connections#authentication-and-network-exposure).
  The manager uses Codex's local daemon and opens no additional inbound port.
- **Your tools:** GitHub (`github.com`, `api.github.com`, `ghcr.io`), any
  registries you pull from, and your own Kubernetes API, Talos API and SSH
  hosts.
- **Extra tools:** GitHub, `mise-versions.jdx.dev`, and wherever each comes from,
  such as `dl.google.com`, `proxy.golang.org` and `sum.golang.org` for Go, or
  `pypi.org` and `files.pythonhosted.org` for Python.

Don't set `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` or `DISABLE_GROWTHBOOK`:
either one turns Remote Control off.

### Docker

The image has the Docker CLI but no engine. To build images from the box, give
it an engine of its own, in a VM, and point the CLI at it with
`DOCKER_HOST=ssh://user@vm`. Never give it the host's socket: whatever can
reach a Docker socket is root on the machine the engine runs on.

## Versions

**`:dev`** is main. Every merge builds it, and so does a weekly run, because gh,
Claude Code, Helm and the Debian packages install their newest version at build
time. Each merge's build is also tagged `:sha-<commit>`, which never moves.
Neither is a release: point a box at `:dev` to try what's merged.

**Releases are cut by hand**, by pushing a tag on main:

    git tag v1.4.0 <commit> && git push origin v1.4.0

Fixes to Claude Code, gh, Helm and Debian reach `:dev` every week, and `X`,
`X.Y` and `latest` only with a release: cut one when `:dev`'s summary lists
something worth having, a security fix above all.

Publishing a release in GitHub's UI pushes the tag too, and keeps the notes you
write. The release is built fresh from the tag, tested on both architectures,
and published as `X.Y.Z`, `X.Y`, `X` and `latest`. Releases only move forward:
a tag that isn't the newest, isn't on main, or skips a number (the next after
`v1.3.1` is `v1.3.2`, `v1.4.0` or `v2.0.0`, with the major in `MAJOR_VERSION`)
is refused.

Each `:dev` run's summary says what a release now would contain, the number
the rules would give it, and the command to tag it:

- **Major:** a big refactor of the image, chosen by raising the number in
  [`MAJOR_VERSION`](MAJOR_VERSION).
- **Minor:** a tool had a major update, or a tool was added or removed. Either
  can break a script that uses it.
- **Patch:** anything else. Minor and patch updates to tools, Debian package
  updates, and changes to the image's own files.

A tool's major version is its first number, except for 0.x versions, where it
is the second, and calendar versions such as mise's `2026.10.25`, where it
never counts. [`scripts/next-version.py`](scripts/next-version.py) applies
these rules, and its tests pin them. The release workflow warns when a tag says
less changed than they do.

- **`X`** gets every release until a big refactor raises the major version. That
  includes tool majors (minor releases), which can break a script.
- **`X.Y`** gets only patch releases.
- **`X.Y.Z`** never changes.

Nothing pulls by itself. To update: `docker compose pull && docker compose up
-d`. Only the newest release gets fixes, Claude Code's and Debian's included,
so a pin on `X.Y` or `X.Y.Z` stops getting them when the next release lands.

To check that an image was built by this repository's release workflow:

    gh attestation verify oci://ghcr.io/jarrodruggiero/opsbox:1 -R jarrodruggiero/opsbox \
      --signer-workflow jarrodruggiero/opsbox/.github/workflows/release.yml

Without `--signer-workflow`, an attestation made by any workflow in the
repository would pass.

### When a release is bad

1. Pin the last good `X.Y.Z` in your compose file.
2. Maintainers: point `X`, `X.Y` and `latest` back at it with `docker buildx
   imagetools create`, then release the fix under the next number.
3. A release that failed can be re-run from the Actions tab ("Re-run failed
   jobs"). After its image is tagged, that re-runs only the provenance and
   the GitHub release. A tag whose release never published is passed over by
   later ones, so the fix can go out as the next number.
4. Never delete a published image version or its git tag.

## Changing it

- **Before adding a tool:** the image is for what most boxes use most days.
  Anything else belongs in a box's own [`tools`](#extra-tools).
- **To add a tool with an official image:** give it its own
  `FROM <image>:<tag>@sha256:<digest> AS <name>` stage, copy its binary out, and
  add it to `TOOLS` in
  [`opsbox-versions`](rootfs/usr/local/bin/opsbox-versions). Dependabot only
  reads FROM lines, so a tool pinned anywhere else never gets updated.
- **To test the scripts:** `python3 -m pytest tests`.
- **To test a built image:** `docker build -t opsbox:dev .`, then
  `OPSBOX_IMAGE=opsbox:dev python3 -m pytest tests/test_image.py`.
- **To try what's merged on a real box:** point it at `:dev`, then back at a
  version once that's released.
- **Keep `main` active.** GitHub turns off scheduled workflows in a public
  repository after 60 days without activity, and the weekly `:dev` build is how
  gh, Claude Code, Helm and Debian fixes show up between releases. It emails
  first; turn the workflow back on from the Actions tab.

## Licence

[MIT](LICENSE).
