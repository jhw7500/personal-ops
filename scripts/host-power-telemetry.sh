#!/usr/bin/env bash
# 1분마다 한 줄: 패키지 온도 · 최고 코어 온도 · 패키지 열 스로틀 누적 · 현재 PL1/PL2 · load1
#
# 왜 필요한가:
#   atop 10분 평균으로는 1초짜리 전력 버스트가 보이지 않는다(#57, 2026-10-19).
#   스로틀 누적 카운터는 그 사이의 모든 에피소드를 적분하므로 1분 간격으로 남겨도
#   "직전 몇 분간 버스트가 얼마나 있었나"와 "크래시 시점에 전력 제한이 걸려 있었나"를
#   다음 부팅의 journal(-b -1)에서 읽을 수 있다. 기록은 읽기 전용이다.
#   쓰기는 아래 드리프트 재적용 하나뿐이고, host-power-limit.service 가 활성일 때만 한다.
set -uo pipefail
pkg=""; maxc=0
for h in /sys/class/hwmon/hwmon*; do
    [ "$(cat "$h/name" 2>/dev/null)" = "coretemp" ] || continue
    for t in "$h"/temp*_input; do
        v=$(( $(cat "$t") / 1000 )); l=$(cat "${t%_input}_label" 2>/dev/null)
        case "$l" in Package*) pkg=$v;; *) [ "$v" -gt "$maxc" ] && maxc=$v;; esac
    done
done
thr=$(cat /sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count 2>/dev/null || echo '?')
z=/sys/class/powercap/intel-rapl:0
pl1=$(( $(cat $z/constraint_0_power_limit_uw 2>/dev/null || echo 0) / 1000000 ))
pl2=$(( $(cat $z/constraint_1_power_limit_uw 2>/dev/null || echo 0) / 1000000 ))
printf 'pkg=%sC maxcore=%sC pkg_throttle=%s PL1=%sW PL2=%sW load1=%s\n' "${pkg:-?}" "$maxc" "$thr" "$pl1" "$pl2" "$(cut -d' ' -f1 /proc/loadavg)"

# 드리프트 감시: 다른 쓰기 주체(예: thermald rapl_controller)가 제한을 되돌리면 기록하고,
# root 로 돌 때(systemd 타이머)는 host-power-limit.sh --apply 로 다시 건다.
# host-power-limit.service 가 활성일 때만 한다. 유닛을 멈추거나 지우면 실험이 끝난 것이므로
# 목표값도 없다 — 실험 종료·즉시 원복 절차(host-power-limit.sh 머리말)가 이 조건에 기댄다.
# 목표값은 host-power-limit.service 의 Environment 에서 읽고, 없으면 스크립트 기본값을 쓴다.
# 2026-10-19 13:52 실측: 적용 5분 뒤 PL1 만 4095 W 로 되돌아갔다(PL2 는 유지).
systemctl is-active --quiet host-power-limit.service || exit 0
want1=150; want2=241
envs=$(systemctl show host-power-limit.service -p Environment --value 2>/dev/null)
for kv in $envs; do case "$kv" in PL1_W=*) want1=${kv#PL1_W=};; PL2_W=*) want2=${kv#PL2_W=};; esac; done
if [ "$pl1" != "$want1" ] || [ "$pl2" != "$want2" ]; then
    printf 'DRIFT: PL1=%sW PL2=%sW (목표 %s/%s) — 다른 주체가 제한을 바꿨다\n' "$pl1" "$pl2" "$want1" "$want2"
    if [ "$(id -u)" -eq 0 ] && [ -x "$(dirname "$0")/host-power-limit.sh" ]; then
        PL1_W="$want1" PL2_W="$want2" "$(dirname "$0")/host-power-limit.sh" --apply | sed 's/^/  reapply: /'
    fi
fi
