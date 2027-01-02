#!/bin/sh
set -eu

case "${1:-}" in
    tui) shift; set -- --tui "$@" ;;
    web) shift; set -- --web "$@" ;;
    both) shift; set -- --tui --web "$@" ;;
    *)
        default_tui=yes
        for arg in "$@"; do
            case "$arg" in
                -h|--help)
                    echo "Usage / 用法: $0 [tui|web|both] [options] (default: tui, zh-CN, 10s)"
                    ;;
                --tui|--web|--serve-json|--json-file|--json-file=*|--list-homes|--hook-config)
                    default_tui=no ;;
            esac
        done
        if [ "$default_tui" = yes ]; then
            set -- --tui "$@"
        fi ;;
esac

root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 -I -c '
import sys
sys.path.insert(0, sys.argv.pop(1))
from turnradar.cli import main
raise SystemExit(main())
' "$root" --interval 10 --lang zh-CN "$@"
