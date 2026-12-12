#!/bin/sh
set -eu

root=$(git rev-parse --show-toplevel)
install -m 0755 "$root/sensor/hooks/pre-commit" "$root/.git/hooks/pre-commit"
echo "pre-commit hook installed at .git/hooks/pre-commit"
