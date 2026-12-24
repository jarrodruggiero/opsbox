# Configuration

## Settings

The setup wizard creates `~/.config/opsbox/config.yaml` in the Home volume.
[`config.yaml`](../config.yaml) is an example with every setting. Restart the
container after editing it.

| YAML | Variable, which wins | Default |
| --- | --- | --- |
| (the file itself) | `OPSBOX_CONFIG` | `~/.config/opsbox/config.yaml` |
| `mode` | `OPSBOX_MODE` | Asked at setup |
| `workdir` | `OPSBOX_WORKDIR` | `~/workspace` |
| `manager.port` | `OPSBOX_MANAGER_PORT` | `8080` |
| `manager.hosts` | `OPSBOX_MANAGER_HOSTS`, comma-separated | IP addresses and `localhost` |
| `manager.max_file_size_bytes` | `OPSBOX_MAX_FILE_SIZE_BYTES` | `1048576` (1 MiB); at most 64 MiB |
| `api.token_file` | `OPSBOX_API_TOKEN_FILE` | Unset: the API is off |
| `api.trusted_tls_proxy` | `OPSBOX_API_TRUSTED_TLS_PROXY`, comma-separated | Unset |
| `environment` | Any variable on the container | Empty |
| `tools` | None | Empty |

- **`environment`** sets defaults for both providers and the shell. The container's
  own variables override them, and values saved on the manager page override both.
- **Mount the config directory writable,** or set `mode` first, so the wizard has
  nothing to save.
- **Don't set** `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` or `DISABLE_GROWTHBOOK`:
  either turns Remote Control off.

## Extra tools

`tools` lists what this box needs beyond the image:

```yaml
tools:
  go: "1.27.5"
  actionlint: "1.7.12"
  "go:golang.org/x/vuln/cmd/govulncheck": "1.11.0"
  # A commit instead of a version, for a tool built from source:
  "pypi:git+https://github.com/newren/git-filter-repo.git": "6f79afc8c90c592a3052e6cc53c2ca8907515bca"  # v2.47.0
```

- **Names** are [mise's](https://mise.jdx.dev/registry.html), short (`mise registry`
  lists them) or prefixed with `go:`, `npm:`, `pypi:`, `aqua:` or `github:`. A `go:`
  tool is built on the box, so list `go` too. Tools that need Debian packages, such
  as a browser, can't be installed this way.
- **Versions** must be quoted, because YAML reads `1.30` as `1.3`. Give exact ones.
  Dependabot doesn't update them.
- **Commits** work for `go:` and `pypi:git+https://…` tools, in full (40
  characters). Unlike a tag, a commit can't be moved to other code. It doesn't fix
  the Python packages the tool depends on.
- **Installing** runs in the background at each start and can take minutes the first
  time. The Claude Code console and `docker logs` report it. A failed tool doesn't
  stop the others, is retried at the next start, and leaves any older version in
  use. Tools live in Home, so a new image keeps them.
- **A tool the image already has** is replaced by yours in sessions and shells, for
  example a `kubectl` within a version of your cluster.
- **To change or remove one,** edit the file and restart; `mise use -g` is undone at
  the next start. `mise uninstall <name>@<version>` frees the space.

## Pinned versions in a repository

When a repository pins its tools in `.mise.toml`, run this once in it:

```sh
mise trust && mise install
```

Its pins then win there, over the image's tools and yours. Do it before running
Terraform in a repository whose CI uses an older version: a newer Terraform can
write state the older one can't read.

Until you trust it, the image's tools ignore the pins, and extra tools refuse to
run there at all. Trust covers the file's exact contents, because a mise config can
run commands: when a pull changes it, read the change and run `mise trust` again.
An untrusted `.tool-versions` is refused the same way.

## Network

Give the box its own address and allow outbound traffic only to:

- **Claude Code:** [its required hosts](https://code.claude.com/docs/en/network-config#network-access-requirements),
  at least `api.anthropic.com`, `claude.ai`, `claude.com` and `platform.claude.com`
  on 443.
- **Codex:** its [authentication and remote connections](https://learn.chatgpt.com/docs/remote-connections#authentication-and-network-exposure).
  It needs no inbound port of its own.
- **Your tools:** GitHub (`github.com`, `api.github.com`, `ghcr.io`), your
  registries, and your Kubernetes, Talos and SSH hosts.
- **Extra tools:** GitHub, `mise-versions.jdx.dev`, and each tool's source, such as
  `dl.google.com`, `proxy.golang.org` and `sum.golang.org` for Go, or `pypi.org` and
  `files.pythonhosted.org` for Python.

## Docker

The image has the Docker CLI but no engine. To build images, run an engine in a VM
and set `DOCKER_HOST=ssh://user@vm`. Never give the box its host's socket: whatever
can reach a Docker socket is root on the machine the engine runs on.

## The Home volume

It must be owned by uid 1000. At each start the entrypoint removes other users'
access to it.

### Unraid

The template is [`unraid/opsbox.xml`](../unraid/opsbox.xml).

- **Make a share for it alone, with SMB and NFS export off.** NFS makes every client
  the owner of 99:100 files, and SMB shares often force root, so an exported share
  exposes the keys to the LAN.
- **Map Home to a folder inside the share,** owned by 1000:1000, never to the share
  itself: Unraid resets a share's top folder to 99:100 and mode 0777 each time the
  array starts.
- **Give the box its own address on br0,** so firewall rules can name it.
