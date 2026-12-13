#!/usr/bin/env sh
# Remove Python bytecode caches and the directories they leave empty.
# Run with: sh scripts/clean-python-cache.sh
set -eu

repo_root=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd -P)
cd "$repo_root"

for source_dir in ./cara ./tests ./scripts ./examples; do
    if [ ! -d "$source_dir" ] || [ -L "$source_dir" ]; then
        continue
    fi

    find "$source_dir" -type f -path "*/__pycache__/*" -name "*.pyc" -exec rm -f {} +

    find "$source_dir" -type d -name __pycache__ -prune -exec sh -eu -c '
        source_dir=$1
        shift

        remove_empty_directories() {
            directory=$1
            while [ "$directory" != "$source_dir" ]; do
                for entry in "$directory"/* "$directory"/.[!.]* "$directory"/..?*; do
                    if [ -e "$entry" ] || [ -L "$entry" ]; then
                        return
                    fi
                done
                rmdir "$directory"
                directory=${directory%/*}
            done
        }

        for cache in "$@"; do
            remove_empty_directories "$cache"
        done
    ' sh "$source_dir" {} +
done
