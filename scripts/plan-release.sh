#!/usr/bin/env bash
#
# plan-release.sh - print the version a release of this image would get, and its notes.
# See usage() or --help for details.

set -euo pipefail

# ---------------------------------------------------------------------------
# constants
# ---------------------------------------------------------------------------

readonly SCRIPT_NAME="${0##*/}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
readonly SCRIPT_DIR
readonly VERSIONS_FILE=/usr/local/share/opsbox/versions.txt
readonly TAG_PATTERN='^v[0-9]+\.[0-9]+\.[0-9]+$'
# ui is the page's vendored terminal, so it's part of the image too.
readonly IMAGE_INPUTS=(Dockerfile .dockerignore rootfs ui)

# Global, not local to main: the EXIT trap that removes it runs after main has
# returned, when a local would be gone (and unbound, which `set -u` turns into
# a failed exit after a successful run).
tmp=""

# ---------------------------------------------------------------------------
# usage and utilities
# ---------------------------------------------------------------------------

# usage - print a usage message and exit.
usage() {
  cat <<EOF
Usage: scripts/plan-release.sh [--notes FILE] [--for vX.Y.Z] CANDIDATE REPOSITORY

Prints the version a release of CANDIDATE would get (vX.Y.Z), or nothing
when nothing has changed since the last release. Releases are cut by hand, by
pushing a tag, so this is advice: the dev build and pull requests show it, and
the release workflow warns when a tag says less changed than this does. A
version that already has an image is skipped: a publish that failed after
tagging leaves one with no git tag, and a published version never changes.

CANDIDATE is an image reference, a local tag or REPOSITORY@sha256:....

REPOSITORY is where releases are published, for example ghcr.io/OWNER/opsbox,
and the last release is REPOSITORY:<last tag without its v>.

--notes FILE writes the release notes there when anything has changed.

--for vX.Y.Z is for releasing that tag, which already exists: it compares
CANDIDATE with the release before it, rather than with the newest tag, which
is this one, and never asks the registry.

Reads MAJOR_VERSION and the git tags of the repository it is run in, needs
git, docker with buildx and python3, and the rules are in
scripts/next-version.py.
EOF
}

# die - print an error message to stderr and exit 1.
die() {
  echo "${SCRIPT_NAME}: error: $*" >&2
  exit 1
}

# repo_root - print the absolute path of the git repository it is run in.
repo_root() {
  git rev-parse --show-toplevel 2>/dev/null \
    || die "run this from inside the opsbox repository: it reads MAJOR_VERSION and the tags there"
}

# ---------------------------------------------------------------------------
# release inputs
# ---------------------------------------------------------------------------

# read_major <repo> - read and validate MAJOR_VERSION from the repo.
read_major() {
  local repo="$1" value
  value="$(tr -d '[:space:]' < "$repo/MAJOR_VERSION")"
  if ! [[ "$value" =~ ^[1-9][0-9]*$ ]]; then
    die "MAJOR_VERSION must be a whole number of 1 or more, not '${value}'"
  fi
  echo "$value"
}

# release_tags <repo> [<before>] - print the release tags (vX.Y.Z) in the
# repo, or those below <before>, oldest first.
release_tags() {
  local repo="$1" before="${2:-}"
  { git -C "$repo" tag --list 'v*'; [[ -z "$before" ]] || echo "$before"; } | \
    { grep -E "$TAG_PATTERN" || true; } | sort -V -u | \
    { if [[ -n "$before" ]]; then sed -n "/^${before//./\\.}\$/q;p"; else cat; fi; }
}

# last_release <repo> <repository> [<before>] - print the newest release tag
# with an image, or the newest below <before>. A tag whose release failed has
# no image, and comparing with it would stop every release after it.
last_release() {
  local repo="$1" repository="$2" before="${3:-}" tag
  while read -r tag; do
    if image_exists "${repository}:${tag#v}"; then
      echo "$tag"
      return 0
    fi
    echo "${SCRIPT_NAME}: $tag has no image, so it isn't the last release" >&2
  done < <(release_tags "$repo" "$before" | sort -V -r)
}

# read_versions <image> <dest> - extract versions.txt from an image.
read_versions() {
  local image="$1" dest="$2"
  if ! docker run --rm --entrypoint cat "$image" "$VERSIONS_FILE" > "$dest"; then
    die "cannot read $VERSIONS_FILE from $image"
  fi
}

# inputs_changed <repo> <tag> - return success when build files changed.
inputs_changed() {
  local repo="$1" tag="$2"
  ! git -C "$repo" diff --quiet "$tag" HEAD -- "${IMAGE_INPUTS[@]}"
}

# image_exists <ref> - return success when the registry has this image. Only
# "not found" about this very image means it doesn't: a missing credential
# helper also says "not found", and reading any other failure that way could
# hand a published version to a second image.
image_exists() {
  local ref="$1" output
  if output="$(docker buildx imagetools inspect "$ref" 2>&1)"; then
    return 0
  elif [[ "$output" == *"$ref: not found"* ]]; then
    return 1
  fi
  die "cannot inspect $ref: $output"
}

# first_free_version <repository> <version> - print the version, or the first
# one after it with no image. The tags only say what was released, so a publish
# that failed after tagging would otherwise be given the same number by every
# later run. A minor or a major (patch 0) moves to the next minor, because X.Y
# only ever takes patches.
first_free_version() {
  local repository="$1" version="$2" major minor patch
  IFS=. read -r major minor patch <<< "${version#v}"
  while image_exists "${repository}:${major}.${minor}.${patch}"; do
    echo "${SCRIPT_NAME}: v${major}.${minor}.${patch} has an image but no git tag, so it is skipped" >&2
    if (( patch == 0 )); then
      minor=$((minor + 1))
    else
      patch=$((patch + 1))
    fi
  done
  echo "v${major}.${minor}.${patch}"
}

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

# main <args> - parse arguments, run next-version.py, then check the registry.
main() {
  local notes="" for="" repo major tag version

  # Parse options.
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -h|--help)
        usage
        exit 0
        ;;
      --notes)
        [[ $# -ge 2 ]] || die "--notes needs a file"
        notes="$2"
        shift 2
        ;;
      --for)
        [[ $# -ge 2 ]] || die "--for needs a version"
        [[ "$2" =~ $TAG_PATTERN ]] || die "--for takes a version like v1.2.3, not '$2'"
        for="$2"
        shift 2
        ;;
      -*)
        usage >&2
        exit 2
        ;;
      *)
        break
        ;;
    esac
  done

  # Exactly 2 positional arguments required.
  [[ $# -eq 2 ]] || { usage >&2; exit 2; }

  local candidate="$1" repository="$2"

  repo="$(repo_root)"
  major="$(read_major "$repo")"
  tag="$(last_release "$repo" "$repository" "$for")"
  tmp="$(mktemp -d)"
  trap 'rm -rf "$tmp"' EXIT

  # Read the candidate's versions.
  read_versions "$candidate" "$tmp/current.txt"

  # Build args for next-version.py.
  local -a args=(--current "$tmp/current.txt" --major "$major")

  if [[ -n "$tag" ]]; then
    # Releases only move forward. Without this, re-running an old workflow run
    # (or dispatching one on a branch) would publish older or unmerged code as
    # the next version, and move `latest` onto it.
    git -C "$repo" merge-base --is-ancestor "$tag" HEAD \
      || die "$tag is not an ancestor of HEAD; refusing to release older or unmerged code"
    read_versions "${repository}:${tag#v}" "$tmp/previous.txt"
    args+=(--previous "$tmp/previous.txt" --last-tag "$tag")
    if inputs_changed "$repo" "$tag"; then
      args+=(--inputs-changed)
    fi
  fi

  if [[ -n "$notes" ]]; then
    args+=(--notes "$notes")
  fi

  version="$(python3 "$SCRIPT_DIR/next-version.py" "${args[@]}")"
  [[ -n "$version" ]] || return 0

  # Releasing a tag: the number is already chosen, and this only says what the
  # rules would have chosen, to compare.
  if [[ -n "$for" ]]; then
    echo "$version"
    return 0
  fi

  first_free_version "$repository" "$version"
}

main "$@"
