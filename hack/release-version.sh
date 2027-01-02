#!/usr/bin/env bash
# The two version shapes this repository publishes, and the one place that decides which is which. Adapted from
# krateo-blueprints/rook-ceph-blueprint hack/release-version.sh at 2f4ce94.
#
#   release     X.Y.Z                    a git tag; release-oci.yaml publishes it to GHCR AND to the Marketplace index.
#   prerelease  X.Y.Z-main.g<sha7>       a commit on main, published to GHCR only, by prerelease.yaml, so a live test
#               X.Y.Z-dev.g<sha7>        (krateo-openstack-blueprint #308 run B) can install it through its
#                                        CompositionDefinition before any tag exists. `dev` is a commit that is not on
#                                        main: installable, never taggable.
#
# A mechanism, not a convention: the shared release-preflight job of release-tag.yaml refuses a version that is not
# plain X.Y.Z before a release publishes anything (the same pattern as `check release`), and prerelease.yaml calls
# `check prerelease` before it stamps or pushes anything, so neither channel can publish the other's shape. hack/validate-prerelease-channel.py runs a table against this file and against copies with each
# pattern loosened.
#
# The pre-release suffix is `g` + seven hex digits, git-describe style, never a bare short sha: a short sha can be all
# digits, and one with a leading zero is not a valid semver identifier, so `helm package` would refuse that commit.
#
# Usage:
#   hack/release-version.sh check release|prerelease VERSION
#   hack/release-version.sh derive COMMIT [BASE]      # needs the tags and origin/main fetched
#
# derive prints BASE-main.g<sha7> (or -dev.). BASE defaults to the next patch after the newest release tag (0.4.3 ->
# 0.4.4): the tree doesn't say reliably which version comes next (examples/composition is bumped only just before a
# release), so the next patch is the pre-release's base unless the dispatcher passes another. A BASE must be plain X.Y.Z
# and newer than every release tag: a pre-release of a version already released would sort BEFORE it and could never
# be the commit tagged.
set -euo pipefail

CORE='(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
RELEASE_RE="^${CORE}\$"
PRERELEASE_RE="^${CORE}-(main|dev)\.g[0-9a-f]{7}\$"

die() { echo "::error::$*" >&2; exit 1; }

check() {
  local channel="${1:-}" version="${2:-}"
  case "$channel" in
    release)
      [[ "$version" =~ $RELEASE_RE ]] \
        || die "release version must be plain X.Y.Z, got '${version}'. A pre-release (X.Y.Z-main.g<sha>) is published by prerelease.yaml, never by a tag."
      ;;
    prerelease)
      [[ "$version" =~ $PRERELEASE_RE ]] \
        || die "pre-release version must be X.Y.Z-main.g<7 hex> or X.Y.Z-dev.g<7 hex>, got '${version}'"
      ;;
    *)
      die "channel must be 'release' or 'prerelease', got '${channel}'"
      ;;
  esac
}

vnewer() { # true when $1 sorts strictly after $2 (both plain X.Y.Z)
  [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n1)" = "$1" ]
}

derive() {
  local commit="${1:-}" base="${2:-}" sha last id version
  [ -n "$commit" ] || die "derive needs a commit"
  sha=$(git rev-parse --verify "${commit}^{commit}") || die "'${commit}' is not a commit here"

  if [ -z "$base" ]; then
    # Every plain tag, not only those merged into the commit.
    last=$(git tag --list | grep -E "$RELEASE_RE" | sort -V | tail -n1 || true)
    [ -n "$last" ] || die "no release tag to derive a base from; pass BASE"
    IFS=. read -r major minor patch <<< "$last"
    base="${major}.${minor}.$((patch + 1))"
  fi
  check release "$base"
  # Every plain tag, not only those merged into the commit: the pre-release must precede a version no release has used.
  last=$(git tag --list | grep -E "$RELEASE_RE" | sort -V | tail -n1 || true)
  if [ -n "$last" ]; then
    vnewer "$base" "$last" || die "base ${base} is not newer than the newest release tag ${last}; pass a newer BASE"
  fi

  # main or not is measured, never assumed: a missing origin/main is a failure, not "dev".
  git rev-parse --verify -q refs/remotes/origin/main >/dev/null \
    || die "origin/main is not fetched, so whether ${sha} is on main cannot be measured"
  if git merge-base --is-ancestor "$sha" refs/remotes/origin/main; then id=main; else id=dev; fi

  version="${base}-${id}.g${sha:0:7}"
  check prerelease "$version"

  # core-provider serves the chart at composition.krateo.io/v<version, dots to dashes> and names the controller objects
  # <plural>-v<that>-controller, where the plural is the CompositionDefinition's name without hyphens, plus "s" (rook's
  # measurement). Kubernetes caps a label value and a DNS-1035 name at 63.
  local cdname n bound
  cdname=$(sed -n 's/^  name:[[:space:]]*\([a-z0-9-]*\)[[:space:]]*$/\1/p' compositiondefinition.yaml | head -n1)
  [ -n "$cdname" ] || die "no metadata.name in $(pwd)/compositiondefinition.yaml; cannot bound the name length"
  n=$(( ${#cdname} - $(printf '%s' "$cdname" | tr -cd '-' | wc -c) + 1 ))
  local name="${version//./-}" sep="-v" suffix="-controller"
  bound=$(( n + ${#sep} + ${#name} + ${#suffix} ))
  [ "$bound" -le 63 ] || die "${version} makes a controller name up to ${bound} characters long; Kubernetes allows 63"

  echo "$version"
}

cmd="${1:-}"; shift || true
case "$cmd" in
  check) check "$@" ;;
  derive) derive "$@" ;;
  *) die "usage: $0 check release|prerelease VERSION | derive COMMIT [BASE]" ;;
esac
