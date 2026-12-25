#!/usr/bin/env bash
# GitHub Actions에서 chatgpt-mcp의 Python 테스트를 파일마다 따로, 빈 홈 폴더로 실행한다.
# 사용법: bash chatgpt-mcp/tests/run-ci.sh
# 러너에서 돌 수 없는 파일은 이유와 함께 ci-excluded.txt에 적는다. 거기 없는 test_*.py는 모두 실행된다.
set -euo pipefail
umask 077
cd "$(dirname "${BASH_SOURCE[0]}")/.."

mapfile -t excluded < <(sed -E 's/[[:space:]]*#.*//; /^$/d' tests/ci-excluded.txt)
for file in "${excluded[@]}"; do
  [[ -f tests/$file ]] || { echo "ci-excluded.txt의 $file 이 tests에 없습니다." >&2; exit 1; }
done
mapfile -t files < <(cd tests && printf '%s\n' test_*.py | grep -vxF "$(printf '%s\n' "${excluded[@]}")")

logs=$(mktemp -d)
export logs

run_one() {
  local file=$1 log=$logs/$1.log home rc=0
  home=$(mktemp -d)
  mkdir "$home/config" "$home/state" "$home/cache" "$home/tmp"
  env HOME="$home" XDG_CONFIG_HOME="$home/config" XDG_STATE_HOME="$home/state" \
    XDG_CACHE_HOME="$home/cache" TMPDIR="$home/tmp" PYTHONDONTWRITEBYTECODE=1 \
    PATH=/usr/local/bin:/usr/bin:/bin \
    timeout 300 /usr/bin/python3 -B -m unittest discover -s tests -p "$file" >"$log" 2>&1 || rc=$?
  if [[ $rc == 0 ]]; then
    echo "통과 $file ($(grep -E '^Ran ' "$log"))"
  else
    echo "실패 $file (종료 코드 $rc)"
    echo "$file" >>"$logs/failed"
  fi
}
export -f run_one

# shellcheck disable=SC2016
printf '%s\n' "${files[@]}" | xargs -P "$(nproc)" -I{} bash -c 'run_one "$1"' _ {}

if [[ -f $logs/failed ]]; then
  while IFS= read -r file; do
    echo "===== $file"
    cat "$logs/$file.log"
  done <"$logs/failed"
fi
tests=$(cat "$logs"/*.log | sed -nE 's/^Ran ([0-9]+) tests?.*/\1/p' | awk '{n += $1} END {print n + 0}')
skipped=$(cat "$logs"/*.log | sed -nE 's/.*skipped=([0-9]+).*/\1/p' | awk '{n += $1} END {print n + 0}')
echo "파일 ${#files[@]}개, 테스트 ${tests}개, 건너뜀 ${skipped}개, 제외 파일 ${#excluded[@]}개"
[[ ! -f $logs/failed ]] || { echo "실패한 파일 $(wc -l <"$logs/failed")개" >&2; exit 1; }
