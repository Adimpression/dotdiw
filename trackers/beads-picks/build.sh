#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
set -eu

if [ "$#" -ne 2 ]; then
    printf '%s\n' 'usage: build.sh <clean Beads 1.4.0-rc.4 source directory> <absolute output path>' >&2
    exit 2
fi
case "$2" in
    /*) output=$2 ;;
    *) printf '%s\n' 'Give an absolute output path.' >&2; exit 2 ;;
esac
source_dir=$(cd "$1" && pwd)
here=$(cd "$(dirname "$0")" && pwd)
if ! grep -q 'Version = "1[.]4[.]0-rc[.]4"' "$source_dir/cmd/bd/version.go"; then
    printf '%s\n' 'Use the Beads 1.4.0-rc.4 source release.' >&2
    exit 2
fi

build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT
cp -R "$source_dir" "$build/beads"
cd "$build/beads"
patch -f -p1 < "$here/selective-close.patch"
mkdir cmd/dotdiw-beads-picks
cp "$here/main.go" cmd/dotdiw-beads-picks/
cp "$here/native-comments.go" internal/storage/embeddeddolt/dotdiw_comments.go
CGO_ENABLED=1 go build -tags=gms_pure_go -o "$output" ./cmd/dotdiw-beads-picks
