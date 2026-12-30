<img src="assets/icon.png" alt="" width="64" align="right">

# opsbox

A container that runs [Claude Code Remote Control](https://code.claude.com/docs/en/remote-control),
[Codex Remote Control](https://learn.chatgpt.com/docs/developer-commands?surface=cli#codex-remote-control)
or both on your own network, with a homelab toolchain and your keys, so you can
work on your infrastructure from the Claude or ChatGPT app.

Unofficial. No affiliation with Anthropic or OpenAI.

- **A manager page** to sign in, open a shell, upload keys, and start, resume and
  watch conversations.
- **The tools:** kubectl, talosctl, Helm, cilium-cli, Terraform, TFLint,
  terraform-docs, gh, the Docker CLI, restic, ShellCheck, uv, Node.js, Python 3,
  mise, psql, adb and the usual command-line tools. Add your own in
  [`config.yaml`](#configure).
- **Locked down:** no root, sudo, setuid binaries or Docker engine. Everything
  personal is in one volume, and none of it is in the image.

## Quick start

With Docker Compose, using [`compose.yaml`](compose.yaml):

```sh
curl -fsSLO https://raw.githubusercontent.com/jarrodruggiero/opsbox/main/compose.yaml
mkdir -m 0700 home && sudo chown 1000:1000 home
docker compose up -d
```

Then open `http://<the box's address>:8080/`:

1. **Choose** Claude Code, Codex or both.
2. **Sign in.** Claude needs an account and plan with Remote Control. For Codex,
   first enable device code sign-in in ChatGPT, under **Settings → Security**.
3. **Connect.** Answer Claude Code's questions in its console, and the box appears
   in the Claude app. For Codex, use **Pair device**.

Do this promptly, on a trusted network: the first accounts to sign in own the box.

On Unraid, use the [template](unraid/opsbox.xml) and read
[the notes on its share](docs/configuration.md#unraid) first.

## Configure

Everything is optional. Settings go in `~/.config/opsbox/config.yaml` on the box;
restart the container after a change.

```yaml
mode: both                      # claude, codex or both; skips the first question

manager:
  hosts: [opsbox.example.com]   # names the page answers to, besides IP addresses

environment:                    # defaults for both providers and the shell
  TZ: "Australia/Melbourne"

tools:                          # extra tools, installed by mise at each start
  go: "1.27.5"
  actionlint: "1.7.12"
  "go:golang.org/x/vuln/cmd/govulncheck": "1.11.0"

api:                            # the provisioning API, off unless set
  token_file: /run/secrets/opsbox-api-token
  trusted_tls_proxy: [192.0.2.10]
```

[`config.yaml`](config.yaml) shows every setting. [Configuration](docs/configuration.md)
explains them, along with extra tools, pinned versions in a repository, and
network rules.

## Before you trust it with keys

- **A browser signed in to the page can read every key**, and the page is plain
  HTTP. Off a trusted LAN, put HTTPS in front and limit who can reach port 8080.
- **Give the box the narrowest credentials that work.** Claude and Codex can use
  whatever is on it.
- **Trusting `~/workspace` trusts every repository in it**, hooks included. Clone
  code you don't control somewhere else, such as `~/untrusted`.
- **Never mount the host's Docker socket.** To build images, point `DOCKER_HOST`
  at [an engine in a VM](docs/configuration.md#docker).
- **Back up the volume**, and protect it like the keys in it.

## Provision it from code

Turn on the [provisioning API](docs/provisioning-api.md) to set credential files,
environment variables and the box's SSH key over HTTP, or use
[terraform-provider-opsbox](https://github.com/jarrodruggiero/terraform-provider-opsbox):

```hcl
resource "opsbox_file" "kubeconfig" {
  path            = ".kube/config"
  content_wo      = var.kubeconfig # write-only: never in plan or state
  content_version = 1              # raise it to upload new contents
}
```

## Update

```sh
docker compose pull && docker compose up -d
```

| Tag | What it gets |
| --- | --- |
| `1` | Every release, including new major versions of the tools |
| `1.4` | Patch releases only |
| `1.4.0` | Nothing: it never changes |
| `dev` | Every merge, and a weekly rebuild. Not a release |

Only the newest release gets fixes. `opsbox-versions` in the box lists what's
installed, and each release attaches the same list.

## More

- [The manager page](docs/manager.md): consoles, conversations, accounts, keys
- [Configuration](docs/configuration.md): settings, extra tools, network, Unraid
- [Provisioning API](docs/provisioning-api.md)
- [Maintaining opsbox](docs/maintaining.md): tests, adding tools, releases
- [Security policy](SECURITY.md)

[MIT licence](LICENSE).
