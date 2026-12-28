#!/usr/bin/env bash
set -euo pipefail

root_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ "${1:-run}" != run ]]; then
  exec bash "$root_dir/script/build_and_run_swift.sh" "$@"
fi

dictator_python="$(command -v python3 || command -v python)"
"$dictator_python" "$root_dir/desktop/build.py"

case "$(uname -s)" in
  Darwin) exec open "$root_dir/desktop/dist/Dictator.app" ;;
  MINGW*|MSYS*|CYGWIN*) exec "$root_dir/desktop/dist/Dictator/Dictator.exe" ;;
  *) exec "$root_dir/desktop/dist/Dictator/Dictator" ;;
esac
