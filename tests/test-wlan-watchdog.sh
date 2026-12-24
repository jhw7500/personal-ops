#!/bin/bash
# wlan_watchdog.sh 를 가짜 USB·무선 상태와 가상 시계 위에서 그대로 실행한다.
# bwrap 안에서만 돌므로 실제 USB·네트워크·/var/log 는 바뀌지 않는다.

set -uo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WATCHDOG="${REPO_ROOT}/scripts/wlan/wlan_watchdog.sh"
TEST_ROOT=$(mktemp -d "${TMPDIR:-/tmp}/personal-ops-wlan-watchdog.XXXXXX")
START_EPOCH=1700000000
FAILURES=0

for tool in bwrap /usr/sbin/iw; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        printf 'ERROR %s is required\n' "$tool" >&2
        exit 1
    fi
done

BIN="${TEST_ROOT}/bin"
mkdir -p "$BIN"

cat > "${BIN}/date" <<'EOF'
#!/bin/bash
exec /usr/bin/date -d "@$(<"$FAKE/clock")" "$@"
EOF

# 가상 시계를 진행시키고 그 시각까지의 사건을 적용한다. 끝 시각이 되면 워치독을 끝낸다.
cat > "${BIN}/sleep" <<'EOF'
#!/bin/bash
now=$(( $(<"$FAKE/clock") + $1 ))
printf '%s\n' "$now" > "$FAKE/clock"
elapsed=$(( now - START_EPOCH ))
while read -r at action; do
    [ "$at" -le "$elapsed" ] || break
    case "$action" in
        plug)
            mkdir -p "$FAKE/usb/1-1"
            echo 0bda > "$FAKE/usb/1-1/idVendor"
            echo c812 > "$FAKE/usb/1-1/idProduct"
            echo 1 > "$FAKE/usb/1-1/authorized"
            # 커널은 꽂을 때마다 새 장치 번호를 준다
            echo x >> "$FAKE/plugs"
            wc -l < "$FAKE/plugs" > "$FAKE/usb/1-1/devnum"
            ;;
        unplug) rm -rf "$FAKE/usb/1-1"; echo down > "$FAKE/net/wlan0/operstate" ;;
        linkup) echo up > "$FAKE/net/wlan0/operstate" ;;
        fwerror) printf '%s\n' $(( START_EPOCH + at )) >> "$FAKE/fwerror" ;;
        end) kill "$PPID"; exit 0 ;;
    esac
    sed -i 1d "$FAKE/events"
done < <(cat "$FAKE/events")
EOF

cat > "${BIN}/iw" <<'EOF'
#!/bin/bash
[ "$(<"$FAKE/net/wlan0/operstate")" = up ] && echo "Connected to 02:00:00:00:00:01 (on wlan0)"
exit 0
EOF

cat > "${BIN}/ip" <<'EOF'
#!/bin/bash
[ "$(<"$FAKE/net/wlan0/operstate")" = up ] || exit 0
case " $* " in
    *" -br "*) echo "wlan0 UP 192.0.2.5/24" ;;
    *" -o "*)  echo "5: wlan0 inet 192.0.2.5/24 scope global wlan0" ;;
    *)         echo "    inet 192.0.2.5/24 scope global wlan0" ;;
esac
EOF

# 요청한 시각 뒤에 기록된 펌웨어 오류만 낸다.
cat > "${BIN}/journalctl" <<'EOF'
#!/bin/bash
from=
while [ $# -gt 0 ]; do
    [ "$1" = --since ] && from=$2
    shift
done
case "$from" in
    "") echo "host kernel: ok"; exit 0 ;;
    @*) from=${from#@} ;;
    -*s) from=${from%s}; from=$(( $(<"$FAKE/clock") + from )) ;;
    *) echo "unexpected --since: $from" >&2; exit 1 ;;
esac
[ -e "$FAKE/fwerror" ] || exit 0
while read -r at; do
    [ "$at" -ge "$from" ] && echo "kernel: rtw_8822cu 1-1:1.2: failed to get tx report from firmware"
done < "$FAKE/fwerror"
exit 0
EOF

printf '#!/bin/bash\nexit 0\n' > "${BIN}/ping"
cp "${BIN}/ping" "${BIN}/networkctl"
chmod +x "${BIN}"/*

# run_watchdog <이름> <"초 사건" ...>: 로그를 ${FAKE}/log/wlan-watchdog.log 에 남긴다.
run_watchdog() {
    FAKE="${TEST_ROOT}/$1"
    shift
    mkdir -p "$FAKE/usb" "$FAKE/net/wlan0" "$FAKE/log"
    echo down > "$FAKE/net/wlan0/operstate"
    printf '%s\n' "$START_EPOCH" > "$FAKE/clock"
    printf '%s\n' "$@" > "$FAKE/events"
    LOG="$FAKE/log/wlan-watchdog.log"
    FAKE="$FAKE" START_EPOCH="$START_EPOCH" "$BIN/sleep" 0    # 0초 사건은 시작 전에 적용한다
    timeout 100 bwrap --unshare-user --uid 0 --gid 0 --unshare-net --unshare-pid --die-with-parent \
        --ro-bind / / --dev /dev --proc /proc \
        --bind "$FAKE" "$FAKE" \
        --bind "$FAKE/usb" /sys/bus/usb/devices \
        --bind "$FAKE/net" /sys/class/net \
        --bind "$FAKE/log" /var/log \
        --ro-bind "$BIN/iw" /usr/sbin/iw \
        --setenv FAKE "$FAKE" --setenv START_EPOCH "$START_EPOCH" \
        --setenv PATH "$BIN:/usr/sbin:/usr/bin:/sbin:/bin" --setenv TZ UTC \
        /bin/bash "$WATCHDOG" > "$FAKE/stdout" 2> "$FAKE/stderr"
    # 끝 사건까지 갔는지 확인한다. 도중에 죽은 실행을 '조용함'으로 읽지 않기 위해서다.
    if [ "$(cat "$FAKE/events")" != "${!#}" ]; then
        printf '  did not reach the end event; stderr: %s\n' "$(head -c 300 "$FAKE/stderr")" >&2
        return 1
    fi
}

# expect_count <횟수> <문자열>
expect_count() {
    local got
    got=$(grep -cF -- "$2" "$LOG")
    [ "$got" -eq "$1" ] && return 0
    printf '  expected %s x "%s", got %s\n' "$1" "$2" "$got" >&2
    return 1
}

# logged_at <문자열>: 처음 기록된 시각을 시작부터의 초로 낸다.
logged_at() {
    local line
    line=$(grep -F -m1 -- "$1" "$LOG") || return 1
    printf '%s\n' $(( $(TZ=UTC /usr/bin/date -d "${line:0:19}" +%s) - START_EPOCH ))
}

test_absent_dongle_is_reported_once_and_never_recovered() {
    run_watchdog absent "2700 end" || return 1
    expect_count 1 "동글 없음" && expect_count 0 "복구 트리거" && expect_count 0 "복구 불가"
}

# 꽂힌 채 끊겨 있다가 뽑힌 동글이다. 뽑히기 전의 끊긴 시간이 남아 있으면 다시 꽂자마자 리셋된다.
test_dongle_plugged_after_long_absence_is_not_reset_at_once() {
    run_watchdog plug-late "0 plug" "1000 unplug" "2700 plug" "3700 end" || return 1
    expect_count 1 "동글 없음" && expect_count 1 "동글 연결 확인" && expect_count 0 "복구 트리거"
}

test_each_absence_is_reported() {
    run_watchdog replug "0 plug" "0 linkup" "200 unplug" "400 plug" "400 linkup" "600 unplug" "800 end" || return 1
    expect_count 2 "동글 없음" && expect_count 1 "동글 연결 확인" && expect_count 0 "복구 트리거"
}

test_last_resort_reset_still_runs_with_the_dongle_present() {
    run_watchdog last-resort "0 plug" "1900 end" || return 1
    expect_count 1 "복구 트리거" && expect_count 1 "최후 안전망" || return 1
    local at
    at=$(logged_at "복구 트리거")
    [ "$at" -ge 1800 ] && [ "$at" -lt 1830 ] || { printf '  last resort at %ss\n' "$at" >&2; return 1; }
}

test_last_resort_counts_from_the_moment_the_dongle_returns() {
    run_watchdog last-resort-late "2700 plug" "4600 end" || return 1
    expect_count 1 "복구 트리거" || return 1
    local at
    at=$(logged_at "복구 트리거")
    [ "$at" -ge 4500 ] && [ "$at" -lt 4530 ] || { printf '  last resort at %ss\n' "$at" >&2; return 1; }
}

test_firmware_hang_still_resets_quickly() {
    run_watchdog firmware "0 plug" "0 linkup" "0 fwerror" "300 end" || return 1
    expect_count 0 "복구 트리거" || return 1
    run_watchdog firmware-down "0 plug" "0 fwerror" "60 end" || return 1
    expect_count 1 "펌웨어 행 확인" && expect_count 1 "복구 시작"
}

test_firmware_errors_before_the_unplug_do_not_reset_the_replugged_dongle() {
    run_watchdog old-errors "0 plug" "0 linkup" "200 fwerror" "200 unplug" "230 plug" "400 end" || return 1
    expect_count 1 "동글 연결 확인" && expect_count 0 "복구 트리거"
}

test_firmware_errors_after_the_replug_still_reset() {
    run_watchdog new-errors "0 plug" "0 linkup" "200 fwerror" "200 unplug" "230 plug" "260 fwerror" "300 end" || return 1
    expect_count 1 "복구 트리거" && expect_count 1 "펌웨어 행 확인" || return 1
    local at
    at=$(logged_at "복구 트리거")
    [ "$at" -ge 260 ] && [ "$at" -lt 275 ] || { printf '  reset at %ss\n' "$at" >&2; return 1; }
}

# 네 번째 복구가 실패한 뒤 240초를 쉬는 동안 뽑았다 꽂는다. 그동안은 '동글 없음'을 볼 수 없다.
test_replug_during_recovery_backoff_restarts_the_last_resort_count() {
    run_watchdog backoff-replug "0 plug" "2350 unplug" "2400 plug" "4100 end" || return 1
    [ "$(logged_at "240초 대기")" -lt 2350 ] || { printf '  the replug was not inside the backoff\n' >&2; return 1; }
    expect_count 4 "복구 트리거" && expect_count 0 "동글 없음" && expect_count 1 "동글 연결 확인"
}

for name in $(compgen -A function test_); do
    if "$name"; then
        printf 'PASS %s\n' "$name"
    else
        printf 'FAIL %s\n' "$name"
        FAILURES=$((FAILURES + 1))
    fi
done

if [ "$FAILURES" -ne 0 ]; then
    printf '%s test(s) failed; run data kept in %s\n' "$FAILURES" "$TEST_ROOT" >&2
    exit 1
fi
rm -rf -- "$TEST_ROOT"
printf 'ALL WLAN WATCHDOG TESTS PASSED\n'
