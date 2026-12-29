# opsbox: Docker image for running Claude Code Remote Control on a small
# always-on machine. Keys (kubeconfig, talosconfig, SSH keys, gh and Claude
# sign-ins) live ONLY in the volume mounted at /home/opsbox, never in the
# image. The image is public: no hostnames, IPs or usernames other than
# opsbox.
#
# Tools come from official images tracked by Dependabot, signed vendor apt
# repositories for gh and Claude Code, and official archives for Helm and Codex.
#
# A tool's image comes from its own project's registry where it publishes
# one (ghcr.io, quay.io, registry.k8s.io). The rest are Docker Hub's, named
# as docker.io/... so that Dependabot reads Docker Hub's full list of tags:
# mirror.gcr.io only lists the tags someone has already pulled through it.
# CI and releases still pull them through mirror.gcr.io, as a BuildKit
# mirror, because Docker Hub rate-limits GitHub's shared runners.

# Each tool gets its own FROM stage so Dependabot, which reads FROM lines
# only, can bump it. An image named directly in COPY --from=<image> would
# never be updated.
FROM registry.k8s.io/kubectl:v1.38.0@sha256:7e9c684fa950b451d3e0a1a70f58ed5896873280819abdf83987bddbac65e9c5 AS kubectl
FROM ghcr.io/siderolabs/talosctl:v1.15.0@sha256:b11cfd5c80686481e074072dfa07c4588336285be0de42dde7e67f047f857533 AS talosctl
FROM docker.io/hashicorp/terraform:1.17.3@sha256:6d6999dfef9c3b8c2e2b34bd13cd8c5f856b17565933d505c62add4893891a0f AS terraform
FROM ghcr.io/terraform-linters/tflint:v0.66.0@sha256:65b9944a9274c4989492c1d79998c2801664bf8a55fddb4bd3a9e6d73a006ddc AS tflint
FROM quay.io/terraform-docs/terraform-docs:0.25.1@sha256:7b2a74a2b9a9e6af41200335da47b73a64c39a0edd5afb91bc921f0a77eae681 AS terraform-docs
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM quay.io/cilium/cilium-cli:v0.20.3@sha256:55a110d613a2dd88cacc5995ac2ee2b832c0e331db8f7c64a584a2ce0b534788 AS cilium
FROM docker.io/library/node:26.15.1-trixie-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS node
FROM docker.io/library/docker:29.10.2-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439 AS docker
FROM ghcr.io/restic/restic:0.20.0@sha256:ccb3af1abb107769156f339823d746722eba67bed2d0590a775a566ae7fc2454 AS restic
FROM docker.io/koalaman/shellcheck:v0.12.0@sha256:58f379f5dc85dd049c9795f66706745f7cf9c8638f5149f4a5b87c0d42de4149 AS shellcheck
FROM ghcr.io/jdx/mise:2026.12.16@sha256:56408e625c655ac0a9ae581fbfc88f986ac84c2493baa4ece90601d526d872e9 AS mise
# The terminal on the manager page is xterm.js, vendored here from
# ui/package-lock.json: npm ci checks every package against the lockfile's
# hash and runs none of their install scripts. Dependabot keeps the lockfile
# current.
FROM node AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM docker.io/library/debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
ARG TARGETARCH
# CHECKPOINT_DISABLE stops Terraform (and the HashiCorp tools) calling home
# on every run.
ENV LANG=C.UTF-8 CHECKPOINT_DISABLE=1

# Debian packages needed by the tools and the homelab workflow. libatomic1
# is for node, whose own image has it in its base. adb is for Android devices
# on the network, such as wall panels with network adb (tcp/5555). A rebuild
# picks up Debian security fixes before the base image's digest moves.
RUN set -eu; \
    DEBIAN_FRONTEND=noninteractive apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get -y upgrade; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        adb \
        bash-completion \
        bind9-dnsutils \
        ca-certificates \
        curl \
        file \
        gawk \
        git \
        iproute2 \
        iputils-ping \
        jq \
        less \
        libatomic1 \
        make \
        netcat-openbsd \
        openssh-client \
        openssl \
        postgresql-client \
        procps \
        python3 \
        python3-yaml \
        ripgrep \
        rsync \
        sqlite3 \
        tini \
        tmux \
        tzdata \
        unzip \
        xz-utils; \
    rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 1000 --user-group --shell /bin/bash opsbox

# Install the complete Codex package, including the Linux sandbox and daemon
# helpers. The manager and daemon both use the version baked into the image.
RUN set -eu; \
    codex_version=0.180.0; \
    case "$TARGETARCH" in \
      amd64) codex_arch=x86_64; codex_sha=2cb8bcc392ab7d5a18e767bbd7350fbd88d499ada25d6ba7baaf33dc10b70cb2 ;; \
      arm64) codex_arch=aarch64; codex_sha=bb96fb69894e0047233cb116a231cb14048c48245dd3a78cc4133925e5c580d8 ;; \
      *) exit 1 ;; \
    esac; \
    codex_asset="codex-package-${codex_arch}-unknown-linux-musl.tar.gz"; \
    curl -fsSL --retry 3 -o /tmp/codex-package.tar.gz "https://github.com/openai/codex/releases/download/rust-v${codex_version}/${codex_asset}"; \
    printf '%s  %s\n' "$codex_sha" /tmp/codex-package.tar.gz | sha256sum -c -; \
    install -d -m 0755 /opt/codex /etc/codex; \
    tar --no-same-owner -xzf /tmp/codex-package.tar.gz -C /opt/codex; \
    find /opt/codex -perm /6000 -type f -exec chmod a-s {} +; \
    ln -s /opt/codex/bin/codex /usr/local/bin/codex; \
    printf '[features]\ndaemon_updates = false\n' > /etc/codex/requirements.toml; \
    rm /tmp/codex-package.tar.gz

# gh and Claude Code have no official image. The keys are pinned by sha256,
# so a changed key fails the build instead of being trusted silently. When a
# vendor rotates a key, check the new fingerprint against its documentation
# and update the hash. The documented fingerprints:
#   gh (github.com/cli/cli, docs/install_linux.md):
#     2C6106201985B60E6C7AC87323F3D4EA75716059
#     7F38BBB59D064DBCB3D84D725612B36462313325
#   Claude Code (code.claude.com/docs/en/setup):
#     31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE
# Claude Code comes from its `latest` channel. `stable` is about a week behind
# and skips releases with major regressions, but a Claude Code older than a
# model keeps the `opus` and `sonnet` names on the model before it. The brake
# on a bad release is here instead: a new version arrives only with a new
# image, because package-manager installs do not auto-update.
RUN set -eu; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL -o /etc/apt/keyrings/githubcli-archive-keyring.gpg https://cli.github.com/packages/githubcli-archive-keyring.gpg; \
    curl -fsSL -o /etc/apt/keyrings/claude-code.asc https://downloads.claude.ai/keys/claude-code.asc; \
    printf '6084d5d7bd8e288441e0e94fc6275570895da18e6751f70f057485dc2d1a811b  /etc/apt/keyrings/githubcli-archive-keyring.gpg\nbd70a5e4a268002704024ceba7f8446024114e94f3f0bdd11c23a9e592be81c6  /etc/apt/keyrings/claude-code.asc\n' | sha256sum -c -; \
    printf 'deb [arch=%s signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main\n' "$(dpkg --print-architecture)" > /etc/apt/sources.list.d/github-cli.list; \
    printf 'deb [signed-by=/etc/apt/keyrings/claude-code.asc] https://downloads.claude.ai/claude-code/apt/latest latest main\n' > /etc/apt/sources.list.d/claude-code.list; \
    DEBIAN_FRONTEND=noninteractive apt-get update; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends gh claude-code; \
    rm -rf /var/lib/apt/lists/*

# Helm has no official image and its apt repository runs weeks behind, so it
# comes from get.helm.sh. The version check keeps a surprise major version, or
# an error page, out. The checksum get.helm.sh serves beside the tarball would
# prove nothing TLS doesn't: whoever could replace one could replace both. So
# the tarball is checked against its maintainers' signature instead (published
# on GitHub's release page), using Helm's KEYS file pinned by sha256 at the
# v4.3.1 tag's commit. A release signed by a key that file doesn't hold fails
# the build; check the new key with the Helm project, then update the pin.
RUN set -eu; \
    version="$(curl -fsSL https://get.helm.sh/helm4-latest-version)"; \
    printf '%s\n' "$version" | grep -Eqx 'v4\.[0-9]+\.[0-9]+' || { echo "unexpected Helm version: $version" >&2; exit 1; }; \
    tarball="helm-${version}-linux-${TARGETARCH}.tar.gz"; \
    cd /tmp; \
    curl -fsSL -o helm-KEYS https://raw.githubusercontent.com/helm/helm/c0d08d0d6d9424d4a14febb5e8a3e51b0dd00dff/KEYS; \
    printf '5de12e8dca75f8a72d1ad4e9a05a6f9de0356ee520bf0bd703bd2d37a536e85b  helm-KEYS\n' | sha256sum -c -; \
    curl -fsSLO "https://get.helm.sh/${tarball}"; \
    curl -fsSL -o "${tarball}.asc" "https://github.com/helm/helm/releases/download/${version}/${tarball}.asc"; \
    sqv --keyring helm-KEYS "${tarball}.asc" "$tarball"; \
    tar -xzf "$tarball" "linux-${TARGETARCH}/helm"; \
    install -m 0755 "linux-${TARGETARCH}/helm" /usr/local/bin/helm; \
    rm -rf helm-KEYS "$tarball" "${tarball}.asc" "linux-${TARGETARCH}"

# The binaries from the tool stages, owned by root. COPY --from keeps the
# source image's owner, and restic's is uid 1000: opsbox itself, which could
# then replace it with one that records RESTIC_PASSWORD.
COPY --chown=0:0 --from=kubectl /bin/kubectl /usr/local/bin/kubectl
COPY --chown=0:0 --from=talosctl /talosctl /usr/local/bin/talosctl
COPY --chown=0:0 --from=terraform /bin/terraform /usr/local/bin/terraform
COPY --chown=0:0 --from=tflint /usr/local/bin/tflint /usr/local/bin/tflint
COPY --chown=0:0 --from=terraform-docs /usr/local/bin/terraform-docs /usr/local/bin/terraform-docs
COPY --chown=0:0 --from=uv /uv /uvx /usr/local/bin/
# node's npm needs its whole module directory
COPY --chown=0:0 --from=node /usr/local/bin/node /usr/local/bin/node
COPY --chown=0:0 --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
# docker stage gives the CLI plus its buildx and compose plugins; the
# engine is never in this image.
COPY --chown=0:0 --from=docker /usr/local/bin/docker /usr/local/bin/docker
COPY --chown=0:0 --from=docker /usr/local/libexec/docker/cli-plugins /usr/local/libexec/docker/cli-plugins
COPY --chown=0:0 --from=cilium /usr/local/bin/cilium /usr/local/bin/cilium
COPY --chown=0:0 --from=restic /usr/bin/restic /usr/local/bin/restic
COPY --chown=0:0 --from=shellcheck /bin/shellcheck /usr/local/bin/shellcheck
COPY --chown=0:0 --from=mise /usr/local/bin/mise /usr/local/bin/mise

# Same links the node image makes.
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

COPY --chown=0:0 --chmod=0755 rootfs/usr/local/bin/ /usr/local/bin/
# The manager writes only under $HOME, so the read-only root still holds.
COPY --chown=0:0 rootfs/usr/local/lib/opsbox/ /usr/local/lib/opsbox/
COPY --chown=0:0 --from=ui /ui/node_modules/@xterm/xterm/lib/xterm.js /usr/local/lib/opsbox/manager/static/xterm.js
COPY --chown=0:0 --from=ui /ui/node_modules/@xterm/xterm/css/xterm.css /usr/local/lib/opsbox/manager/static/xterm.css
COPY --chown=0:0 --from=ui /ui/node_modules/@xterm/addon-fit/lib/addon-fit.js /usr/local/lib/opsbox/manager/static/xterm-addon-fit.js

# Smoke test: every tool must run, on every architecture. It runs as nobody,
# so a tool's first run can't change anything outside the temporary
# directories, and those are emptied below. Its output is also the record the
# release pipeline compares.
USER 65534:65534
RUN set -eu; \
    scratch="$(mktemp -d)"; \
    HOME="$scratch" TMPDIR="$scratch" opsbox-versions > /tmp/versions.txt; \
    rm -rf "$scratch"; \
    cat /tmp/versions.txt
USER root

# Nothing here needs setuid or setgid: the container runs as one user, with
# no sudo, and compose sets no-new-privileges. Without the bits, su, passwd,
# mount and the rest can't raise anyone's privileges in a plain `docker run`
# either.
#
# Interactive shells (`docker exec -it opsbox bash`) start with the same
# umask the entrypoint sets, so what they write is private too, and with the
# settings from the manager page.
RUN set -eu; \
    install -D -m 0644 /tmp/versions.txt /usr/local/share/opsbox/versions.txt; \
    find /tmp /var/tmp -mindepth 1 -delete; \
    find / -xdev -perm /6000 -type f -exec chmod a-s {} +; \
    echo 'umask 077' >> /etc/bash.bashrc; \
    echo '. /usr/local/lib/opsbox/env.sh' >> /etc/bash.bashrc

# mise's shims come before the baked tools, so a repository that pins a
# version in .mise.toml gets that version once someone has run `mise trust`
# and `mise install` in it. Anywhere else, the shim falls through to the
# baked binary. A newer Terraform than a repository's CI uses can write state
# the older one is not guaranteed to read.
#
# MISE_PARANOID makes trust cover one config file's contents, not a whole
# directory: without it, a trusted repository's .mise.toml could change on
# the next pull and run whatever its env templates say, and an untrusted
# .tool-versions would be installed with no trust at all.
ENV MISE_PARANOID=1
ENV PATH=/home/opsbox/.local/bin:/home/opsbox/.local/share/mise/shims:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
ENV SHELL=/bin/bash

USER opsbox
WORKDIR /home/opsbox

# The manager page, plain HTTP; put HTTPS in front of it if it's reachable
# beyond your LAN.
EXPOSE 8080

# tini reaps the sessions' child processes and forwards signals. The manager
# serves the page where a person signs in and answers Remote Control's
# questions, and answers none on its own. It runs claude remote-control with
# --spawn same-dir, which settles the one question that has a safe default.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/opsbox-entrypoint"]
CMD ["manager"]
