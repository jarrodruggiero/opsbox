# Maintaining opsbox

## Where the tools come from

| Tool | Source | How it stays current |
| --- | --- | --- |
| kubectl, talosctl, Terraform, TFLint, terraform-docs, uv, Node.js and npm, the Docker CLI, cilium-cli, restic, ShellCheck, mise | Each project's own image, pinned by digest | Dependabot pull requests |
| Claude Code (latest channel), gh | The vendor's signed apt repository | Every build |
| Helm 4 | get.helm.sh, checked against its maintainers' signature | Every build |
| Codex | The official package, checked by checksum | Update the version and both checksums in the Dockerfile |
| Everything else | Debian 13 (trixie) | Every build |

`:dev` is built at every merge and each week.

## Changing it

- **Adding a tool:** the image is for what most boxes use most days. Anything else
  belongs in a box's own [`tools`](configuration.md#extra-tools). For one with an
  official image, add a `FROM <image>:<tag>@sha256:<digest> AS <name>` stage
  (Dependabot reads only FROM lines), copy its binary out, and add it to `TOOLS` in
  [`opsbox-versions`](../rootfs/usr/local/bin/opsbox-versions).
- **Testing the scripts:** `python3 -m pytest tests`
- **Testing an image:** `docker build -t opsbox:dev .`, then
  `OPSBOX_IMAGE=opsbox:dev python3 -m pytest tests/test_image.py`
- **Trying a merge on a real box:** point it at `:dev`, or at `:sha-<commit>`, which
  never moves.
- **Keep `main` active.** GitHub turns off a public repository's scheduled workflows
  after 60 days without activity, and the weekly build with them. Turn it back on
  from the Actions tab.

## Releasing

Push a tag on main:

```sh
git tag v1.4.1 <commit> && git push origin v1.4.1
```

Or publish a release in GitHub's UI, which keeps the notes you write. The image is
built fresh from the tag, tested on both architectures, and published as `X.Y.Z`,
`X.Y`, `X` and `latest`.

Fixes to Claude Code, gh, Helm and Debian reach those tags only with a release, so
cut one when `:dev`'s summary lists something worth having, a security fix above
all. Each `:dev` run's summary gives the changes, the next number and the command:

- **Major:** a big refactor, chosen by raising [`MAJOR_VERSION`](../MAJOR_VERSION).
- **Minor:** a tool was added, removed or had a major update.
- **Patch:** anything else.

For a 0.x tool the second number counts as its major, and a calendar version never
does. [`scripts/next-version.py`](../scripts/next-version.py) applies the rules. The
workflow warns when a tag says less changed than they do, and refuses one that isn't
the newest, isn't on main, or skips a number.

## When a release is bad

1. Pin the last good `X.Y.Z` in your compose file.
2. Point `X`, `X.Y` and `latest` back at it with `docker buildx imagetools create`,
   then release the fix under the next number.
3. Re-run a failed release from the Actions tab (**Re-run failed jobs**). Once its
   image is tagged, that re-runs only the provenance and the GitHub release. A tag
   that never published is passed over, so the fix can take the next number.
4. Never delete a published image version or its git tag.

## Checking where an image came from

```sh
gh attestation verify oci://ghcr.io/jarrodruggiero/opsbox:1 -R jarrodruggiero/opsbox \
  --signer-workflow jarrodruggiero/opsbox/.github/workflows/release.yml
```

Without `--signer-workflow`, an attestation made by any workflow in the repository
would pass.
