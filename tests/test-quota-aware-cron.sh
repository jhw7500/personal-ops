#!/bin/bash

set -uo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CLI_INIT_SCRIPT="${REPO_ROOT}/cli-init/claude-init.sh"
CODEX_INIT_SCRIPT="${REPO_ROOT}/cli-init/codex-init.sh"
SESSION_SUMMARY_SCRIPT="${REPO_ROOT}/session-summary/session-summary.sh"
TEST_ROOT=$(mktemp -d /tmp/personal-ops-quota-aware.XXXXXX)
STUB_CLAUDE="${TEST_ROOT}/claude-stub"
STUB_CODEX="${TEST_ROOT}/codex-stub"
FAILURES=0

cleanup() {
    case "$TEST_ROOT" in
        /tmp/personal-ops-quota-aware.*) rm -rf -- "$TEST_ROOT" ;;
    esac
}
trap cleanup EXIT

if ! command -v bwrap >/dev/null 2>&1; then
    printf 'ERROR bwrap is required: refusing to run Claude stubs without network isolation\n' >&2
    exit 1
fi

cat > "$STUB_CLAUDE" <<'EOF'
#!/bin/bash
set -u

{
    printf 'call'
    printf '<%s>' "$@"
    printf '\n'
} >> "$CLAUDE_STUB_CALLS"

case "${CLAUDE_STUB_MODE:-success}" in
    auth)
        printf '%s\n' 'Authentication failed: please login' >&2
        exit 1
        ;;
    auth-401)
        printf '%s\n' 'Failed to authenticate. API Error: 401 Invalid authentication credentials' >&2
        exit 1
        ;;
    auth-api)
        printf '%s\n' 'authentication_error: OAuth token has expired. Please run /login' >&2
        exit 1
        ;;
    auth-slow)
        sleep "${CLAUDE_STUB_SLEEP:-2}"
        printf '%s\n' 'Failed to authenticate. API Error: 401 Invalid authentication credentials' >&2
        exit 1
        ;;
    quota)
        printf '%s\n' "You've hit your usage limit" >&2
        exit 1
        ;;
    quota-weekly)
        printf '%s\n' "You've hit your weekly limit · resets 2pm (Asia/Seoul)" >&2
        exit 1
        ;;
    # claude --print는 오류 문구를 stdout으로 내보낸다. stderr에는 경고만 나온다.
    # 2.1.x에서 없는 모델명으로 호출해 확인(2026-12-24): rc=1, stdout=오류, stderr=경고.
    stdout-model)
        printf '%s\n' 'Warning: claude.ai MCP servers blocked by enterprise policy' >&2
        printf '%s\n' "There's an issue with the selected model (stub). It may not exist."
        exit 1
        ;;
    stdout-long)
        printf 'x%.0s' {1..5000}
        exit 1
        ;;
    warn-without-newline)
        printf '%s' 'Warning: no newline at the end' >&2
        ;;
    stdout-quota)
        printf '%s\n' 'Warning: claude.ai MCP servers blocked by enterprise policy' >&2
        printf '%s\n' "You've hit your weekly limit · resets 2pm (Asia/Seoul)"
        exit 1
        ;;
    quota-api)
        printf '%s\n' 'rate_limit_error: Credit balance is too low' >&2
        exit 1
        ;;
    ignore-term)
        trap '' TERM
        sleep "${CLAUDE_STUB_SLEEP:-4}"
        ;;
    sleep)
        sleep "${CLAUDE_STUB_SLEEP:-3}"
        ;;
esac

if [[ "${1:-}" == "auth" && "${2:-}" == "status" ]]; then
    printf '%s\n' '{"loggedIn":true,"authMethod":"claude.ai"}'
elif [[ -n "${CLAUDE_STUB_OUTPUT_FILE:-}" && -f "$CLAUDE_STUB_OUTPUT_FILE" ]]; then
    /bin/cat "$CLAUDE_STUB_OUTPUT_FILE"
else
    today=$(date +%Y-%m-%d)
    yesterday=$(date -d yesterday +%Y-%m-%d)
    printf '%s\n' \
        '---' '' \
        "## ${today} (${yesterday} ~ ${today})" '' \
        '### 작업 내역' '- **stub**: 완료' '' \
        '### 미완료 항목'
fi
EOF
chmod +x "$STUB_CLAUDE"

cat > "$STUB_CODEX" <<'EOF'
#!/bin/bash
set -u

{
    printf 'call'
    printf '<%s>' "$@"
    printf '\n'
} >> "$CODEX_STUB_CALLS"

has_model_flag=0
for arg in "$@"; do
    if [[ "$arg" == "-m" ]]; then
        has_model_flag=1
    fi
done

# codex exec 세션 출력을 모사한다 (배너·hook 로그·토큰 집계 포함).
emit_session() {
    printf '%s\n' \
        '--------' \
        'workdir: /home/jhw/ai/codex' \
        'model: stub' \
        'approval: never' \
        'sandbox: read-only' \
        '--------' \
        'user' \
        'Reply with OK only.' \
        'hook: SessionStart' \
        'hook: SessionStart Completed' \
        'codex' \
        'OK' \
        'hook: Stop' \
        'hook: Stop Completed' \
        'tokens used' \
        '9,143' \
        'OK'
}

case "${CODEX_STUB_MODE:-success}" in
    fail)
        emit_session
        printf '%s\n' 'stream error: stub failure' >&2
        exit 1
        ;;
    fallback)
        # 지정 모델만 실패하고 기본 모델은 성공한다
        if (( has_model_flag == 1 )); then
            emit_session
            printf '%s\n' 'stream error: model unavailable' >&2
            exit 1
        fi
        ;;
    error-exit-zero)
        # 실제 로그에 남은 전례: stdout 에 에러를 찍고도 exit=0
        printf '%s\n' 'Not inside a trusted directory and --skip-git-repo-check was not specified.'
        exit 0
        ;;
esac

emit_session
exit 0
EOF
chmod +x "$STUB_CODEX"

new_case() {
    local case_dir
    case_dir=$(mktemp -d "${TEST_ROOT}/case.XXXXXX")
    mkdir -p "${case_dir}/module/logs" "${case_dir}/module/archive" \
        "${case_dir}/module/state" "${case_dir}/tmp"
    printf '%s\n' "$case_dir"
}

sandbox_run() {
    local case_dir=$1
    local script=$2
    shift 2

    if [[ -n "${SANDBOX_SCRIPT_ARG:-}" ]]; then
        bwrap --die-with-parent --unshare-net \
            --ro-bind / / \
            --dev /dev \
            --proc /proc \
            --bind "$TEST_ROOT" /mnt \
            --bind "${case_dir}/tmp" /tmp \
            --chdir "$REPO_ROOT" \
            "$@" /bin/bash "$script" "$SANDBOX_SCRIPT_ARG"
    else
        bwrap --die-with-parent --unshare-net \
            --ro-bind / / \
            --dev /dev \
            --proc /proc \
            --bind "$TEST_ROOT" /mnt \
            --bind "${case_dir}/tmp" /tmp \
            --chdir "$REPO_ROOT" \
            "$@" /bin/bash "$script"
    fi
}

run_cli_init() {
    local case_dir=$1
    local mode=${2:-success}
    local sleep_seconds=${3:-0}
    local timeout_seconds=${4:-1}
    local kill_after_seconds=${5:-1}
    local runtime_case="/mnt/${case_dir##*/}"
    local runtime_stub="/mnt/claude-stub"

    sandbox_run "$case_dir" \
        "$CLI_INIT_SCRIPT" \
        env \
        CLAUDE_STUB_CALLS="${runtime_case}/calls" \
        CLAUDE_STUB_MODE="$mode" \
        CLAUDE_STUB_SLEEP="$sleep_seconds" \
        CLAUDE_BIN="$runtime_stub" \
        CLAUDE_INIT_MODULE_DIR="${runtime_case}/module" \
        CLAUDE_INIT_LOCK_FILE="${runtime_case}/tmp/claude-init.lock" \
        CLAUDE_INIT_TIMEOUT_SECONDS="$timeout_seconds" \
        CLAUDE_INIT_TIMEOUT_KILL_AFTER_SECONDS="$kill_after_seconds" \
        CLAUDE_INIT_LOG_MAX_LINES="${TEST_CLI_INIT_LOG_MAX_LINES:-2000}"
}

run_codex_init() {
    local case_dir=$1
    local mode=${2:-success}
    local max_lines=${3:-2000}
    local runtime_case="/mnt/${case_dir##*/}"
    local runtime_stub="/mnt/codex-stub"

    sandbox_run "$case_dir" \
        "$CODEX_INIT_SCRIPT" \
        env \
        CODEX_STUB_CALLS="${runtime_case}/codex-calls" \
        CODEX_STUB_MODE="$mode" \
        CODEX_BIN="$runtime_stub" \
        CODEX_INIT_MODULE_DIR="${runtime_case}/module" \
        CODEX_INIT_LOCK_FILE="${runtime_case}/tmp/codex-init.lock" \
        CODEX_INIT_WORKDIR="${runtime_case}/module" \
        CODEX_INIT_TIMEOUT_SECONDS=5 \
        CODEX_INIT_LOG_MAX_LINES="$max_lines"
}

run_session_summary() {
    local case_dir=$1
    local mode=${2:-success}
    local max_input_bytes=${3:-65536}
    local timeout_seconds=${4:-1}
    local sleep_seconds=${5:-3}
    local kill_after_seconds=${6:-1}
    local runtime_case="/mnt/${case_dir##*/}"
    local runtime_stub="/mnt/claude-stub"
    local runtime_tracker="${REPO_ROOT}/session-summary/resolution-tracker.py"
    if [[ -n "${TEST_TRACKER_BASENAME:-}" ]]; then
        runtime_tracker="${runtime_case}/${TEST_TRACKER_BASENAME}"
    fi

    local remote_args=("REMOTE_HOSTS= ")
    local bind_args=()
    if [[ -n "${TEST_REMOTE_HOSTS_DEFAULT:-}" ]]; then
        remote_args=(-u REMOTE_HOSTS)
    elif [[ -n "${TEST_REMOTE_HOSTS:-}" ]]; then
        remote_args=("REMOTE_HOSTS=${TEST_REMOTE_HOSTS}")
    fi
    if [[ -n "${TEST_FAKE_PROGRAM:-}" ]]; then
        bind_args=(--ro-bind "${case_dir}/${TEST_FAKE_PROGRAM}" "/usr/bin/${TEST_FAKE_PROGRAM}")
    fi

    sandbox_run "$case_dir" \
        "$SESSION_SUMMARY_SCRIPT" \
        "${bind_args[@]}" \
        env "${remote_args[@]}" \
        CLAUDE_STUB_CALLS="${runtime_case}/calls" \
        CLAUDE_STUB_MODE="$mode" \
        CLAUDE_STUB_SLEEP="$sleep_seconds" \
        CLAUDE_STUB_OUTPUT_FILE="${runtime_case}/stub-output" \
        CLAUDE_BIN="$runtime_stub" \
        SESSION_SUMMARY_MODULE_DIR="${runtime_case}/module" \
        SESSION_SUMMARY_LOCK_FILE="${runtime_case}/tmp/session-summary.lock" \
        SESSION_SUMMARY_RESOLUTION_TRACKER="$runtime_tracker" \
        SESSION_SUMMARY_RESOLUTION_TRACKING="${TEST_RESOLUTION_TRACKING:-1}" \
        SESSION_SUMMARY_MAX_INPUT_BYTES="$max_input_bytes" \
        SESSION_SUMMARY_TIMEOUT_SECONDS="$timeout_seconds" \
        SESSION_SUMMARY_TIMEOUT_KILL_AFTER_SECONDS="$kill_after_seconds" \
        SESSION_SUMMARY_QUOTA_BACKOFF_SECONDS="${TEST_QUOTA_BACKOFF_SECONDS:-21600}" \
        SESSION_SUMMARY_AUTH_BACKOFF_SECONDS= \
        INCLUDE_OPENCODE=0 \
        OPENCODE_DB="${runtime_case}/opencode.db" \
        INCLUDE_CC="${TEST_INCLUDE_CC:-0}" \
        CC_PROJECTS_DIR="${runtime_case}/cc-projects" \
        INCLUDE_COMMITS="${TEST_INCLUDE_COMMITS:-0}"
}

run_session_rotate() {
    local case_dir=$1
    local runtime_case="/mnt/${case_dir##*/}"

    SANDBOX_SCRIPT_ARG=rotate sandbox_run "$case_dir" \
        "$SESSION_SUMMARY_SCRIPT" \
        env \
        SESSION_SUMMARY_MODULE_DIR="${runtime_case}/module" \
        SESSION_SUMMARY_LOCK_FILE="${runtime_case}/tmp/session-summary.lock" \
        SESSION_SUMMARY_ARCHIVE_COPY_DIR="${runtime_case}/${TEST_ARCHIVE_COPY:-copy/session-summary}" \
        SESSION_SUMMARY_RESOLUTION_TRACKING="${TEST_RESOLUTION_TRACKING:-1}"
}

call_count() {
    local calls_file=$1
    if [[ -f "$calls_file" ]]; then
        grep -c '^call' "$calls_file" || true
    else
        printf '0\n'
    fi
}

assert_equals() {
    local want=$1
    local got=$2
    local context=$3
    if [[ "$want" != "$got" ]]; then
        printf '  expected %s, got %s (%s)\n' "$want" "$got" "$context" >&2
        return 1
    fi
}

assert_contains() {
    local file=$1
    local literal=$2
    if ! grep -Fq -- "$literal" "$file"; then
        printf '  missing %q in %s\n' "$literal" "$file" >&2
        return 1
    fi
}

assert_not_contains() {
    local file=$1
    local literal=$2
    if grep -Fq -- "$literal" "$file"; then
        printf '  unexpected %q in %s\n' "$literal" "$file" >&2
        return 1
    fi
}

seed_resolution_case() {
    local case_dir=$1
    local repo="${case_dir}/gstApp"
    local runtime_case="/mnt/${case_dir##*/}"
    local runtime_repo="${runtime_case}/gstApp"
    local open_date fix_date today session_time
    open_date=$(date -d '3 days ago' +%Y-%m-%d)
    fix_date=$(date -d yesterday +%Y-%m-%d)
    today=$(date +%Y-%m-%d)
    session_time="${fix_date}T12:00:00+09:00"

    mkdir -p "${repo}/src" "${case_dir}/cc-projects/project"
    git -C "$repo" init -q
    git -C "$repo" config user.name 'Resolution Shell Test'
    git -C "$repo" config user.email 'resolution-shell@example.test'
    printf '%s\n' 'void configure(void) { arg.cam[i].bps = 4096; }' \
        > "${repo}/src/config.c"
    git -C "$repo" add src/config.c
    GIT_AUTHOR_DATE="${open_date}T12:00:00+0900" \
        GIT_COMMITTER_DATE="${open_date}T12:00:00+0900" \
        git -C "$repo" commit -q -m 'feat: initial camera config'
    printf '%s\n' \
        'void configure(void) { arg.cam[i].bps = json_array_length(node); }' \
        > "${repo}/src/config.c"
    git -C "$repo" add src/config.c
    GIT_AUTHOR_DATE="${fix_date}T12:00:00+0900" \
        GIT_COMMITTER_DATE="${fix_date}T12:00:00+0900" \
        git -C "$repo" commit -q -m 'chore: build directory cleanup'
    SEEDED_FIX_SHA=$(git -C "$repo" rev-parse HEAD)
    SEEDED_ITEM_ID=$(python3 -c \
        'import hashlib,sys; print("unresolved-" + hashlib.sha256("\0".join(sys.argv[1:]).encode()).hexdigest()[:12])' \
        "$open_date" gstApp 'bps 배열 길이 불일치' "$runtime_repo")

    printf '%s\n' \
        '# Claude 세션 요약' '' \
        '> 자동 생성 파일.' '' \
        "## ${open_date} (${open_date} ~ ${open_date})" '' \
        '### 미완료 항목' \
        '- [ ] bps 배열 길이 불일치 — gstApp — 중' \
        > "${case_dir}/module/logs/session-summary.md"

    printf '{"type":"user","timestamp":"%s","sessionId":"resolution-shell-session","cwd":"%s","message":{"content":"bps 설정 수정"}}\n' \
        "$session_time" "$runtime_repo" \
        > "${case_dir}/cc-projects/project/session.jsonl"

    printf '%s\n' \
        '---' '' \
        "## ${today} (${fix_date} ~ ${today})" '' \
        '### 작업 내역' \
        '- **gstApp**: 설정 검증 수정' '' \
        '### 미완료 항목' \
        "- [x] bps 배열 길이 불일치 — gstApp [resolved by ${SEEDED_FIX_SHA:0:7}]" \
        "<!-- unresolved-id:${SEEDED_ITEM_ID} -->" \
        > "${case_dir}/stub-output"
}

make_tracker_stub() {
    local case_dir=$1
    local mode=$2
    local target="${case_dir}/tracker-stub"
    printf '%s\n' '#!/bin/bash' 'set -u' > "$target"
    case "$mode" in
        prepare-fail)
            printf '%s\n' 'exit 1' >> "$target"
            ;;
        reconcile-fail)
            printf '%s\n' \
                "if [[ \"\${1:-}\" == \"reconcile\" ]]; then exit 1; fi" \
                "exec '${REPO_ROOT}/session-summary/resolution-tracker.py' \"\$@\"" \
                >> "$target"
            ;;
        always-fail)
            printf '%s\n' 'exit 1' >> "$target"
            ;;
    esac
    chmod +x "$target"
}

test_cli_init_uses_non_generative_auth_status() {
    local case_dir calls
    case_dir=$(new_case)
    run_cli_init "$case_dir" >/dev/null 2>&1 || return 1
    calls="${case_dir}/calls"

    assert_equals 1 "$(call_count "$calls")" "health command count" || return 1
    assert_contains "$calls" 'call<auth><status><--json>' || return 1
    if grep -Eq -- '<(-p|--print|--model)>' "$calls"; then
        printf '  health check invoked a generative flag\n' >&2
        return 1
    fi
}

test_cli_init_serializes_overlapping_runs() {
    local case_dir first_pid
    case_dir=$(new_case)

    run_cli_init "$case_dir" sleep 1 3 >/dev/null 2>&1 &
    first_pid=$!
    for _ in $(seq 1 50); do
        [[ -s "${case_dir}/calls" ]] && break
        sleep 0.02
    done
    run_cli_init "$case_dir" success >/dev/null 2>&1 || true
    wait "$first_pid" || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "overlapping health runs" || return 1
    assert_contains "${case_dir}/module/logs/claude-init.log" 'skipped: already running'
}

test_cli_init_classifies_timeout_without_generation() {
    local case_dir
    case_dir=$(new_case)
    run_cli_init "$case_dir" sleep 3 >/dev/null 2>&1 || true

    assert_equals 1 "$(call_count "${case_dir}/calls")" "timed out health calls" || return 1
    assert_contains "${case_dir}/module/logs/claude-init.log" 'class=timeout' || return 1
    if grep -Eq -- '<(-p|--print|--model)>' "${case_dir}/calls"; then
        printf '  timed health check invoked a generative flag\n' >&2
        return 1
    fi
}

test_cli_init_hard_kills_term_ignoring_process() {
    local case_dir started elapsed
    case_dir=$(new_case)
    started=$(date +%s)
    run_cli_init "$case_dir" ignore-term 4 1 1 >/dev/null 2>&1 || true
    elapsed=$(( $(date +%s) - started ))

    if (( elapsed >= 4 )); then
        printf '  cli init exceeded hard timeout: %ss\n' "$elapsed" >&2
        return 1
    fi
    assert_contains "${case_dir}/module/logs/claude-init.log" 'class=timeout'
}

test_cli_init_trims_log_to_max_lines() {
    local case_dir log
    case_dir=$(new_case)
    log="${case_dir}/module/logs/claude-init.log"
    seq 1 50 > "$log"

    TEST_CLI_INIT_LOG_MAX_LINES=10 run_cli_init "$case_dir" success >/dev/null 2>&1 || return 1

    assert_equals 10 "$(wc -l < "$log")" "trimmed claude-init log lines" || return 1
    assert_contains "$log" 'Claude auth health check ok' || return 1
    if [[ "$(head -n 1 "$log")" == "1" ]]; then
        printf '  oldest claude-init log lines survived trimming\n' >&2
        return 1
    fi
}

test_cli_init_falls_back_to_default_trim_on_invalid_config() {
    local case_dir log
    case_dir=$(new_case)
    log="${case_dir}/module/logs/claude-init.log"

    TEST_CLI_INIT_LOG_MAX_LINES=abc run_cli_init "$case_dir" success >/dev/null 2>&1 || return 1

    assert_contains "$log" 'invalid CLAUDE_INIT_LOG_MAX_LINES=abc' || return 1
    assert_contains "$log" 'Claude auth health check ok'
}

test_codex_init_summarizes_successful_session() {
    local case_dir log
    case_dir=$(new_case)
    log="${case_dir}/module/logs/codex-init.log"

    run_codex_init "$case_dir" success >/dev/null 2>&1 || return 1

    assert_contains "$log" 'codex exit=0 reply="OK"' || return 1
    assert_not_contains "$log" 'hook: SessionStart' || return 1
    assert_not_contains "$log" 'tokens used' || return 1
    assert_equals 2 "$(wc -l < "$log")" "successful codex run log lines"
}

test_codex_init_records_reply_when_error_exits_zero() {
    local case_dir log
    case_dir=$(new_case)
    log="${case_dir}/module/logs/codex-init.log"

    run_codex_init "$case_dir" error-exit-zero >/dev/null 2>&1 || return 1

    assert_contains "$log" 'Not inside a trusted directory' || return 1
    assert_contains "$log" 'codex exit=0'
}

test_codex_init_keeps_full_output_when_run_fails() {
    local case_dir log
    case_dir=$(new_case)
    log="${case_dir}/module/logs/codex-init.log"

    run_codex_init "$case_dir" fail >/dev/null 2>&1 && return 1

    assert_contains "$log" 'gpt-5.4-mini 실패' || return 1
    assert_contains "$log" 'hook: SessionStart' || return 1
    assert_contains "$log" 'stream error: stub failure'
}

test_codex_init_falls_back_to_default_model() {
    local case_dir log calls
    case_dir=$(new_case)
    log="${case_dir}/module/logs/codex-init.log"
    calls="${case_dir}/codex-calls"

    run_codex_init "$case_dir" fallback >/dev/null 2>&1 || return 1

    assert_equals 2 "$(call_count "$calls")" "codex invocations" || return 1
    assert_contains "$log" 'gpt-5.4-mini 실패' || return 1
    assert_contains "$log" 'codex exit=0 reply="OK"'
}

test_codex_init_trims_log_to_max_lines() {
    local case_dir log
    case_dir=$(new_case)
    log="${case_dir}/module/logs/codex-init.log"
    seq 1 50 > "$log"

    run_codex_init "$case_dir" success 10 >/dev/null 2>&1 || return 1

    assert_equals 10 "$(wc -l < "$log")" "trimmed codex-init log lines" || return 1
    assert_contains "$log" 'codex exit=0' || return 1
    if [[ "$(head -n 1 "$log")" == "1" ]]; then
        printf '  oldest codex-init log lines survived trimming\n' >&2
        return 1
    fi
}

test_summary_uses_one_bounded_low_effort_call() {
    local case_dir calls
    case_dir=$(new_case)
    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    calls="${case_dir}/calls"

    assert_equals 1 "$(call_count "$calls")" "summary model calls" || return 1
    assert_contains "$calls" '<--print>' || return 1
    assert_contains "$calls" '<--model><haiku>' || return 1
    assert_contains "$calls" '<--effort><low>' || return 1
    assert_contains "$calls" '<--tools><>' || return 1
    assert_contains "$calls" '<--disable-slash-commands>' || return 1
    assert_contains "$calls" '<--no-session-persistence>'
}

test_summary_serializes_overlapping_runs() {
    local case_dir first_pid
    case_dir=$(new_case)

    run_session_summary "$case_dir" sleep 65536 3 1 1 >/dev/null 2>&1 &
    first_pid=$!
    for _ in $(seq 1 50); do
        [[ -s "${case_dir}/calls" ]] && break
        sleep 0.02
    done
    run_session_summary "$case_dir" success >/dev/null 2>&1 || true
    wait "$first_pid" || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "overlapping summary runs" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'skipped: already running'
}

test_summary_quota_creates_six_hour_backoff() {
    local case_dir marker now until
    case_dir=$(new_case)
    now=$(date +%s)
    run_session_summary "$case_dir" quota >/dev/null 2>&1 || return 1
    run_session_summary "$case_dir" success >/dev/null 2>&1 || return 1
    marker="${case_dir}/module/state/claude-backoff"

    assert_equals 1 "$(call_count "${case_dir}/calls")" "quota backoff call count" || return 1
    assert_contains "$marker" 'reason=quota' || return 1
    until=$(awk -F= '$1 == "until_epoch" {print $2}' "$marker")
    if (( until < now + 21590 || until > now + 21630 )); then
        printf '  quota backoff is not six hours: %s\n' "$until" >&2
        return 1
    fi
}

test_summary_auth_creates_six_hour_backoff() {
    local case_dir marker now until
    case_dir=$(new_case)
    now=$(date +%s)
    run_session_summary "$case_dir" auth >/dev/null 2>&1 || return 1
    run_session_summary "$case_dir" success >/dev/null 2>&1 || return 1
    marker="${case_dir}/module/state/claude-backoff"

    assert_equals 1 "$(call_count "${case_dir}/calls")" "auth backoff call count" || return 1
    assert_contains "$marker" 'reason=auth' || return 1
    until=$(awk -F= '$1 == "until_epoch" {print $2}' "$marker")
    if (( until < now + 21590 || until > now + 21630 )); then
        printf '  auth backoff is not six hours: %s\n' "$until" >&2
        return 1
    fi
}

test_summary_auth_backoff_is_anchored_to_run_start() {
    local case_dir marker started until
    case_dir=$(new_case)
    run_session_summary "$case_dir" auth-slow 65536 5 2 >/dev/null 2>&1 || return 1
    marker="${case_dir}/module/state/claude-backoff"

    started=$(awk -F= '$1 == "started_epoch" {print $2}' "$marker")
    until=$(awk -F= '$1 == "until_epoch" {print $2}' "$marker")
    assert_equals 21600 "$(( until - started ))" "auth backoff anchor" || return 1
}

test_summary_classifies_real_quota_error_corpus() {
    local mode case_dir marker
    for mode in quota-weekly quota-api; do
        case_dir=$(new_case)
        run_session_summary "$case_dir" "$mode" >/dev/null 2>&1 || return 1
        marker="${case_dir}/module/state/claude-backoff"
        assert_contains "$marker" 'reason=quota' || return 1
    done
}

test_summary_classifies_real_auth_error_corpus() {
    local mode case_dir marker
    for mode in auth-401 auth-api; do
        case_dir=$(new_case)
        run_session_summary "$case_dir" "$mode" >/dev/null 2>&1 || return 1
        marker="${case_dir}/module/state/claude-backoff"
        assert_contains "$marker" 'reason=auth' || return 1
    done
}

test_summary_records_stdout_errors_without_classifying() {
    local case_dir log
    case_dir=$(new_case)
    run_session_summary "$case_dir" stdout-model >/dev/null 2>&1 || return 1
    log="${case_dir}/module/logs/summary.log"
    assert_contains "$log" "There's an issue with the selected model (stub)" || return 1
    assert_contains "$log" 'Claude 호출 실패 class=other exit=1' || return 1

    # stdout에는 모델 본문이 섞일 수 있어 분류와 호출 보류에는 쓰지 않는다.
    case_dir=$(new_case)
    run_session_summary "$case_dir" stdout-quota >/dev/null 2>&1 || return 1
    assert_contains "${case_dir}/module/logs/summary.log" "You've hit your weekly limit" || return 1
    if [[ -e "${case_dir}/module/state/claude-backoff" ]]; then
        printf '  stdout text created a backoff marker\n' >&2
        return 1
    fi
}

test_summary_classifies_timeout() {
    local case_dir
    case_dir=$(new_case)
    run_session_summary "$case_dir" sleep 65536 1 >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "timeout model calls" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'class=timeout'
}

test_summary_hard_kills_term_ignoring_process() {
    local case_dir started elapsed
    case_dir=$(new_case)
    started=$(date +%s)
    run_session_summary "$case_dir" ignore-term 65536 1 4 1 >/dev/null 2>&1 || return 1
    elapsed=$(( $(date +%s) - started ))

    if (( elapsed >= 4 )); then
        printf '  summary exceeded hard timeout: %ss\n' "$elapsed" >&2
        return 1
    fi
    assert_contains "${case_dir}/module/logs/summary.log" 'class=timeout'
}

test_summary_rotate_waits_for_running_summary() {
    local case_dir summary_pid rotate_pid archive_file
    case_dir=$(new_case)

    run_session_summary "$case_dir" sleep 65536 3 1 1 >/dev/null 2>&1 &
    summary_pid=$!
    for _ in $(seq 1 50); do
        [[ -s "${case_dir}/calls" ]] && break
        sleep 0.02
    done
    run_session_rotate "$case_dir" >/dev/null 2>&1 &
    rotate_pid=$!

    wait "$summary_pid" || return 1
    wait "$rotate_pid" || return 1
    archive_file=$(find "${case_dir}/module/archive" -type f -name 'summary-*.md' -print -quit)
    if [[ -z "$archive_file" ]]; then
        printf '  rotate did not archive the completed summary\n' >&2
        return 1
    fi
    assert_contains "$archive_file" '- **stub**: 완료' || return 1
    if [[ -e "${case_dir}/module/logs/session-summary.md" ]]; then
        printf '  rotate left the completed summary in the active file\n' >&2
        return 1
    fi
}

test_summary_recovers_open_item_from_latest_archive_after_rotate() {
    local case_dir marker summary state opened
    opened=$(date -d '2 days ago' +%Y-%m-%d)
    case_dir=$(new_case)
    marker='unresolved-555555555555'
    summary="${case_dir}/module/logs/session-summary.md"
    state="${case_dir}/module/state/unresolved-items.json"
    printf '%s\n' \
        '# Claude 세션 요약' '' \
        "## ${opened}" '' \
        '### 미완료 항목' \
        '- [ ] 주간 이월 확인 — unknown — 중' \
        "<!-- unresolved-id:${marker} -->" \
        > "$summary"
    printf '%s\n' \
        "{\"schema\":1,\"items\":[{\"id\":\"${marker}\",\"text\":\"주간 이월 확인\",\"project\":\"unknown\",\"priority\":\"중\",\"opened_on\":\"${opened}\",\"identity_repo_key\":\"unmapped:1\",\"repo_path\":null,\"baseline_head\":null,\"status\":\"open\",\"resolution\":null,\"verification\":\"repo-unmapped\"}]}" \
        > "$state"

    run_session_rotate "$case_dir" >/dev/null 2>&1 || return 1

    assert_contains "$summary" '- [ ] 주간 이월 확인 — unknown — 중' || return 1
    assert_contains "$summary" "<!-- unresolved-id:${marker} -->" || return 1
    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_contains "$summary" '- [ ] 주간 이월 확인 — unknown — 중 [검증 필요]' || return 1
    assert_contains "$summary" "<!-- unresolved-id:${marker} -->" || return 1
    python3 - "$state" "$marker" <<'PY' || return 1
import json, sys
state = json.load(open(sys.argv[1], encoding="utf-8"))
assert len(state["items"]) == 1
assert state["items"][0]["id"] == sys.argv[2]
assert state["items"][0]["status"] == "open"
PY
}

test_summary_rejects_invalid_tracking_config_before_rotate() {
    local case_dir summary original
    case_dir=$(new_case)
    summary="${case_dir}/module/logs/session-summary.md"
    original="${case_dir}/original-summary.md"
    printf '%s\n' \
        '# Claude 세션 요약' '' \
        '## 2026-05-09 (2026-05-08 ~ 2026-05-09)' '' \
        '### 미완료 항목' \
        '- [ ] 설정 검증 — unknown — 중' \
        > "$summary"
    cp "$summary" "$original"

    if TEST_RESOLUTION_TRACKING=invalid \
        run_session_rotate "$case_dir" >/dev/null 2>&1; then
        printf '  rotate accepted invalid tracking config\n' >&2
        return 1
    fi
    cmp -s "$original" "$summary" || {
        printf '  rotate mutated summary before config validation\n' >&2
        return 1
    }
    if find "${case_dir}/module/archive" -type f -name 'summary-*.md' | grep -q .; then
        printf '  rotate archived summary before config validation\n' >&2
        return 1
    fi
}

test_summary_selects_prior_archive_by_period_not_mtime() {
    local case_dir marker summary state old_archive latest_archive opened
    opened=$(date -d '2 days ago' +%Y-%m-%d)
    case_dir=$(new_case)
    marker='unresolved-666666666666'
    summary="${case_dir}/module/logs/session-summary.md"
    state="${case_dir}/module/state/unresolved-items.json"
    old_archive="${case_dir}/module/archive/summary-2026-08-13_2026-08-19.md"
    latest_archive="${case_dir}/module/archive/summary-2026-08-20_2026-08-26.md"
    printf '%s\n' '# Claude 세션 요약' > "$summary"
    printf '%s\n' \
        '# Claude 세션 요약' '' \
        '## 2026-08-19 (2026-08-18 ~ 2026-08-19)' '' \
        '### 미완료 항목' \
        > "$old_archive"
    printf '%s\n' \
        '# Claude 세션 요약' '' \
        "## ${opened}" '' \
        '### 미완료 항목' \
        '- [ ] archive period 확인 — unknown — 중' \
        "<!-- unresolved-id:${marker} -->" \
        > "$latest_archive"
    touch -d '2030-01-01 00:00:00' "$old_archive"
    touch -d '2020-01-01 00:00:00' "$latest_archive"
    printf '%s\n' \
        "{\"schema\":1,\"items\":[{\"id\":\"${marker}\",\"text\":\"archive period 확인\",\"project\":\"unknown\",\"priority\":\"중\",\"opened_on\":\"${opened}\",\"identity_repo_key\":\"unmapped:1\",\"repo_path\":null,\"baseline_head\":null,\"status\":\"open\",\"resolution\":null,\"verification\":\"repo-unmapped\"}]}" \
        > "$state"

    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_contains "$summary" '- [ ] archive period 확인 — unknown — 중 [검증 필요]' || return 1
    assert_contains "$summary" "<!-- unresolved-id:${marker} -->"
}

test_summary_input_has_last_replies_and_no_internal_sessions() {
    local case_dir projects day calls
    case_dir=$(new_case)
    projects="${case_dir}/cc-projects"
    day=$(date -d yesterday +%Y-%m-%d)
    mkdir -p "${projects}/work" "${projects}/-home-user--claude-mem-observer-sessions--1"
    python3 - "$projects" "$day" "$(date +%Y-%m-%d)" <<'PY' || return 1
import json, sys
from pathlib import Path
root, day, today = Path(sys.argv[1]), sys.argv[2], sys.argv[3]

def write(name, session, *records):
    lines = []
    for kind, when, text, extra in records:
        message = {"content": [{"type": "text", "text": text}], **extra.pop("message", {})}
        lines.append({"type": kind, "timestamp": when, "sessionId": session,
                      "cwd": "/work/demo", "message": message, **extra})
    (root / name).write_text("".join(json.dumps(line) + "\n" for line in lines))

# The same first message twice: the later session holds the current state.
write("work/early.jsonl", "early-session",
      ("user", f"{day}T09:00:00+09:00", "로그 수정 진행", {}),
      ("assistant", f"{day}T09:10:00+09:00", "EARLY-REPLY", {}))
write("work/later.jsonl", "later-session",
      ("user", f"{day}T15:00:00+09:00", "로그 수정 진행", {}),
      ("assistant", f"{day}T15:05:00+09:00", "MIDDLE-REPLY", {}),
      ("assistant", f"{day}T15:10:00+09:00", "HEAD-CUT" + "가" * 400 + "\n\n배포 여부를 정해 주세요 LAST-REPLY", {}),
      ("assistant", f"{day}T15:11:00+09:00", "SUBAGENT-REPLY", {"isSidechain": True}),
      ("assistant", f"{day}T15:12:00+09:00", "SYNTHETIC-REPLY", {"message": {"model": "<synthetic>"}}),
      ("assistant", f"{today}T00:10:00+09:00", "NEXT-DAY-REPLY", {}))
write("-home-user--claude-mem-observer-sessions--1/observer.jsonl", "observer-session",
      ("user", f"{day}T10:00:00+09:00", "OBSERVER-PROMPT", {}))
PY

    TEST_INCLUDE_CC=1 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    calls="${case_dir}/calls"
    assert_equals 1 "$(call_count "$calls")" "last reply calls" || return 1
    assert_equals 1 "$(grep -c '로그 수정 진행.*배포 여부를 정해 주세요 LAST-REPLY$' "$calls")" \
        "one row with the last reply of the latest session" || return 1
    for unwanted in EARLY-REPLY MIDDLE-REPLY HEAD-CUT SUBAGENT-REPLY SYNTHETIC-REPLY \
        NEXT-DAY-REPLY OBSERVER-PROMPT; do
        assert_not_contains "$calls" "$unwanted" || return 1
    done
    assert_contains "$calls" 'D에 없는 새 미완료 항목' || return 1
    assert_contains "$calls" '최대 5건'
}

test_summary_and_rotate_drop_old_and_closed_items() {
    local case_dir summary old recent
    old=$(date -d '7 days ago' +%Y-%m-%d)
    recent=$(date -d '6 days ago' +%Y-%m-%d)
    for mode in summary rotate; do
        case_dir=$(new_case)
        summary="${case_dir}/module/logs/session-summary.md"
        printf '%s\n' \
            '# Claude 세션 요약' '' "## ${old}" '' '### 미완료 항목' \
            '- [ ] 오래된 일 — unknown — 중' '<!-- unresolved-id:unresolved-0000000000aa -->' '' \
            "## ${recent}" '' '### 미완료 항목' \
            '- [ ] 최근 일 — unknown — 중' '<!-- unresolved-id:unresolved-0000000000bb -->' \
            '- [ ] 손으로 닫은 일 — unknown — 중' '<!-- unresolved-id:unresolved-0000000000cc -->' \
            > "$summary"
        printf '%s\n' 'unresolved-0000000000cc' > "${case_dir}/module/state/closed-items.txt"
        if [[ "$mode" == summary ]]; then
            run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
            sed -i "1,/^## $(date +%Y-%m-%d)/d" "$summary"
        else
            run_session_rotate "$case_dir" >/dev/null 2>&1 || return 1
        fi
        assert_contains "$summary" 'unresolved-0000000000bb' || return 1
        assert_not_contains "$summary" 'unresolved-0000000000aa' || return 1
        assert_not_contains "$summary" 'unresolved-0000000000cc' || return 1
    done
}

test_rotate_copies_every_archive() {
    local case_dir copy
    case_dir=$(new_case)
    copy="${case_dir}/copy/session-summary"
    mkdir "${case_dir}/copy"
    printf '%s\n' 'older week' > "${case_dir}/module/archive/summary-2026-08-13_2026-08-19.md"
    printf '%s\n' '# Claude 세션 요약' 'this week' > "${case_dir}/module/logs/session-summary.md"

    run_session_rotate "$case_dir" >/dev/null 2>&1 || return 1

    diff -r "${case_dir}/module/archive" "$copy" || return 1
    assert_equals 2 "$(find "$copy" -type f | wc -l)" "copied archives" || return 1
    assert_equals 700 "$(stat -c %a "$copy")" "copy directory mode" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" '아카이브 사본 저장'
}

test_rotate_repairs_a_cut_off_copy() {
    local case_dir name=summary-2026-08-13_2026-08-19.md
    case_dir=$(new_case)
    mkdir -p "${case_dir}/copy/session-summary"
    printf '%s\n' 'older week in full' > "${case_dir}/module/archive/${name}"
    touch -d '7 days ago' "${case_dir}/module/archive/${name}"
    # 복사가 도중에 끊기면 사본은 잘리고 수정 시각은 원본보다 늦다.
    printf '%s' 'older' > "${case_dir}/copy/session-summary/${name}"
    printf '%s\n' '# Claude 세션 요약' 'this week' > "${case_dir}/module/logs/session-summary.md"

    run_session_rotate "$case_dir" >/dev/null 2>&1 || return 1

    diff -r "${case_dir}/module/archive" "${case_dir}/copy/session-summary"
}

test_rotate_succeeds_without_the_copy_disk() {
    local case_dir
    case_dir=$(new_case)
    printf '%s\n' '# Claude 세션 요약' 'this week' > "${case_dir}/module/logs/session-summary.md"

    TEST_ARCHIVE_COPY=missing-disk/session-summary \
        run_session_rotate "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(find "${case_dir}/module/archive" -name 'summary-*.md' | wc -l)" "archive" || return 1
    [[ ! -e "${case_dir}/missing-disk" ]] || return 1
    assert_contains "${case_dir}/module/logs/summary.log" '아카이브 사본 실패'
}

# 긴 세션 40건을 만든다. 표식은 첫 메시지의 200자·300자 자리와 마지막 답변의 끝 300자·150자 자리에 있다.
write_long_sessions() {
    mkdir -p "$1/work"
    python3 - "$1/work" "$(date -d yesterday +%Y-%m-%d)" <<'PY'
import json, sys
from pathlib import Path
root, day = Path(sys.argv[1]), sys.argv[2]
for i in range(40):
    first = f"F{i:02d}" + "가" * 180 + "AT200" + "나" * 106 + "AT300X"
    reply = "다" * 200 + "R300" + "다" * 146 + "R150" + "라" * 141 + f"END{i:02d}"
    assert len(first) == 300 and len(reply) == 500
    lines = [{"type": kind, "timestamp": f"{day}T10:{i:02d}:{sec}+09:00", "sessionId": f"long-{i:02d}",
              "cwd": "/work/demo", "message": {"content": [{"type": "text", "text": text}]}}
             for kind, sec, text in (("user", "00", first), ("assistant", "30", reply))]
    (root / f"{i:02d}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
PY
}

test_summary_shortens_sessions_before_the_input_limit() {
    local case_dir limit want got marker
    # 한도 / 입력에 남아야 하는 R300 R150 END AT200 AT300X 개수
    while read -r limit want; do
        case_dir=$(new_case)
        write_long_sessions "${case_dir}/cc-projects" || return 1
        TEST_INCLUDE_CC=1 run_session_summary "$case_dir" success "$limit" >/dev/null 2>&1 || return 1
        assert_equals 1 "$(call_count "${case_dir}/calls")" "calls at limit ${limit}" || return 1
        got=""
        for marker in R300 R150 'END[0-9][0-9]' AT200 AT300X; do
            got+="$(grep -oE "$marker" "${case_dir}/calls" | wc -l) "
        done
        assert_equals "$want" "${got% }" "markers at limit ${limit}" || return 1
    done <<'CASES'
100000 40 40 40 40 40
65536 0 40 40 40 40
50000 0 0 0 40 40
40000 0 0 0 40 0
CASES
    assert_contains "${case_dir}/module/logs/summary.log" '입력이 한도를 넘어 세션 목록을 줄임' || return 1

    case_dir=$(new_case)
    write_long_sessions "${case_dir}/cc-projects" || return 1
    TEST_INCLUDE_CC=1 run_session_summary "$case_dir" success 20000 >/dev/null 2>&1 || return 1
    assert_equals 0 "$(call_count "${case_dir}/calls")" "calls when shortening is not enough" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'class=input-limit'
}

test_summary_keeps_sessions_after_a_broken_character() {
    local case_dir day
    case_dir=$(new_case)
    day=$(date -d yesterday +%Y-%m-%d)
    mkdir -p "${case_dir}/cc-projects/work"
    # 목록은 늦은 세션부터 쓴다. 깨진 문자가 든 줄에서 멈추면 이른 세션이 사라진다.
    python3 - "${case_dir}/cc-projects/work" "$day" <<'PY' || return 1
import json, sys
from pathlib import Path
root, day = Path(sys.argv[1]), sys.argv[2]
for name, hour, reply in (("later", 15, "잘린 문자 \ud83d LATER-REPLY"), ("early", 9, "EARLY-REPLY")):
    lines = [{"type": kind, "timestamp": f"{day}T{hour:02d}:{minute}:00+09:00", "sessionId": name,
              "cwd": "/work/demo", "message": {"content": [{"type": "text", "text": text}]}}
             for kind, minute, text in (("user", "00", name), ("assistant", "10", reply))]
    (root / f"{name}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
PY

    TEST_INCLUDE_CC=1 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_contains "${case_dir}/calls" 'LATER-REPLY' || return 1
    assert_contains "${case_dir}/calls" 'EARLY-REPLY'
}

test_summary_rejects_oversized_prompt_without_model_call() {
    local case_dir
    case_dir=$(new_case)
    run_session_summary "$case_dir" success 64 >/dev/null 2>&1 || return 1

    assert_equals 0 "$(call_count "${case_dir}/calls")" "input-limit model calls" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'class=input-limit'
}

test_summary_rejects_invalid_numeric_config_before_model_call() {
    local case_dir
    case_dir=$(new_case)
    TEST_QUOTA_BACKOFF_SECONDS=bad run_session_summary "$case_dir" success >/dev/null 2>&1 || return 1

    assert_equals 0 "$(call_count "${case_dir}/calls")" "invalid-config model calls" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'class=other invalid_config=SESSION_SUMMARY_QUOTA_BACKOFF_SECONDS'

    case_dir=$(new_case)
    run_session_summary "$case_dir" success bad >/dev/null 2>&1 || return 1
    assert_equals 0 "$(call_count "${case_dir}/calls")" "invalid input config model calls" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'class=other invalid_config=SESSION_SUMMARY_MAX_INPUT_BYTES'
}

test_summary_publishes_supported_resolution_and_state_once() {
    local case_dir summary state calls
    case_dir=$(new_case)
    seed_resolution_case "$case_dir"

    TEST_INCLUDE_CC=1 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    summary="${case_dir}/module/logs/session-summary.md"
    state="${case_dir}/module/state/unresolved-items.json"
    calls="${case_dir}/calls"
    assert_equals 1 "$(call_count "$calls")" "supported resolution calls" || return 1
    assert_equals 1 "$(grep -Fc -- "[resolved by ${SEEDED_FIX_SHA:0:7}]" "$summary")" \
        "supported resolution publication" || return 1
    assert_contains "$summary" "<!-- unresolved-id:${SEEDED_ITEM_ID} -->" || return 1
    python3 - "$state" "$SEEDED_FIX_SHA" <<'PY' || return 1
import json, sys
state = json.load(open(sys.argv[1], encoding="utf-8"))
assert len(state["items"]) == 1
assert state["items"][0]["status"] == "resolved"
assert state["items"][0]["resolution"]["commit"] == sys.argv[2]
PY
    assert_contains "$calls" "ITEM ${SEEDED_ITEM_ID}" || return 1
    assert_contains "$calls" "CANDIDATE ${SEEDED_FIX_SHA:0:7}" || return 1
    assert_contains "$calls" '커밋 제목만으로 해결 처리 금지' || return 1
    assert_contains "$calls" '숫자·단위·코드 심볼' || return 1
}

test_summary_downgrades_unsupported_resolution() {
    local case_dir summary state
    case_dir=$(new_case)
    seed_resolution_case "$case_dir"
    sed -i "s/${SEEDED_FIX_SHA:0:7}/deadbee/" "${case_dir}/stub-output"

    TEST_INCLUDE_CC=1 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    summary="${case_dir}/module/logs/session-summary.md"
    state="${case_dir}/module/state/unresolved-items.json"
    assert_equals 1 "$(call_count "${case_dir}/calls")" "unsupported resolution calls" || return 1
    assert_contains "$summary" '- [ ] bps 배열 길이 불일치 — gstApp — 중 [검증 필요]' || return 1
    assert_not_contains "$summary" '[resolved by deadbee]' || return 1
    python3 - "$state" <<'PY' || return 1
import json, sys
state = json.load(open(sys.argv[1], encoding="utf-8"))
assert len(state["items"]) == 1
assert state["items"][0]["status"] == "open"
PY
}

test_summary_prepare_failure_skips_model_and_publication() {
    local case_dir
    case_dir=$(new_case)
    make_tracker_stub "$case_dir" prepare-fail

    TEST_TRACKER_BASENAME=tracker-stub run_session_summary "$case_dir" >/dev/null 2>&1 || true

    assert_equals 0 "$(call_count "${case_dir}/calls")" "prepare failure calls" || return 1
    assert_contains "${case_dir}/module/logs/summary.log" 'resolution tracker prepare failed' || return 1
    if [[ -e "${case_dir}/module/logs/session-summary.md" ]]; then
        printf '  prepare failure published a summary\n' >&2
        return 1
    fi
}

test_summary_reconcile_failure_never_publishes_generated_output() {
    local case_dir summary
    case_dir=$(new_case)
    make_tracker_stub "$case_dir" reconcile-fail

    TEST_TRACKER_BASENAME=tracker-stub run_session_summary "$case_dir" >/dev/null 2>&1 || true

    summary="${case_dir}/module/logs/session-summary.md"
    assert_equals 1 "$(call_count "${case_dir}/calls")" "reconcile failure calls" || return 1
    assert_contains "$summary" '_(요약 실패: other, see logs/summary.log)_' || return 1
    assert_not_contains "$summary" '- **stub**: 완료' || return 1
    if [[ -e "${case_dir}/module/state/unresolved-items.json" ]]; then
        printf '  reconcile failure replaced state\n' >&2
        return 1
    fi
}

test_summary_publishes_when_model_adds_explanation() {
    local case_dir summary
    case_dir=$(new_case)
    seed_resolution_case "$case_dir"
    printf '\n%s\n' '해결 처리 근거: 후보 커밋이 항목을 해결합니다.' >> "${case_dir}/stub-output"

    TEST_INCLUDE_CC=1 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    summary="${case_dir}/module/logs/session-summary.md"
    assert_contains "$summary" '- **gstApp**: 설정 검증 수정' || return 1
    assert_not_contains "$summary" '해결 처리 근거' || return 1
    assert_not_contains "$summary" '요약 실패' || return 1
    assert_contains "${case_dir}/module/logs/summary.log" '해결 처리 근거: 후보 커밋이'
}

test_summary_keeps_rejected_output_for_diagnosis() {
    local case_dir rejected
    case_dir=$(new_case)
    printf '%s\n' '---' '' \
        "## $(date +%Y-%m-%d) ($(date -d yesterday +%Y-%m-%d) ~ $(date +%Y-%m-%d))" '' \
        '### 미완료 항목' \
        '- [x] 필드가 부족한 완료 — unknown [resolved by deadbee]' \
        > "${case_dir}/stub-output"

    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    rejected="${case_dir}/module/state/rejected-generated.md"
    assert_contains "${case_dir}/module/logs/session-summary.md" '_(요약 실패: other' || return 1
    cmp -s "${case_dir}/stub-output" "$rejected" || {
        printf '  rejected output was not kept verbatim\n' >&2
        return 1
    }
    assert_equals 600 "$(stat -c %a "$rejected")" "rejected output mode"
}

today_heading_count() {
    grep -c "^## $(date +%Y-%m-%d) ($(date -d yesterday +%Y-%m-%d) ~" "$1" || true
}

test_summary_caps_logged_stdout() {
    local case_dir
    case_dir=$(new_case)
    run_session_summary "$case_dir" stdout-long >/dev/null 2>&1 || return 1

    assert_equals 2000 "$(grep 'Claude stdout:' "${case_dir}/module/logs/summary.log" | tr -cd x | wc -c)" \
        "logged stdout length"
}

test_summary_marks_failure_when_rejected_output_cannot_be_kept() {
    local case_dir
    case_dir=$(new_case)
    printf '%s\n' '---' '' "## $(date +%Y-%m-%d)" '' '### 미완료 항목' \
        '- [x] 필드가 부족한 완료 — unknown [resolved by deadbee]' \
        > "${case_dir}/stub-output"
    printf '%s\n' '#!/bin/bash' 'exit 1' > "${case_dir}/install"
    chmod +x "${case_dir}/install"

    TEST_FAKE_PROGRAM=install run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_contains "${case_dir}/module/logs/session-summary.md" '_(요약 실패: other' || return 1
    assert_contains "${case_dir}/module/logs/summary.log" '거부된 출력 보관 실패'
}

test_retry_skips_success_logged_after_unterminated_warning() {
    local case_dir
    case_dir=$(new_case)
    TEST_RESOLUTION_TRACKING=0 run_session_summary "$case_dir" warn-without-newline >/dev/null 2>&1 || return 1
    TEST_RESOLUTION_TRACKING=0 SANDBOX_SCRIPT_ARG=retry \
        run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry after unterminated warning calls"
}

test_retry_ignores_success_text_quoted_in_log() {
    local case_dir today
    case_dir=$(new_case)
    today=$(date +%Y-%m-%d)
    printf '[%s] Claude stdout: [%s] 요약 추가 완료: quoted\n' "$today" "$today" \
        > "${case_dir}/module/logs/summary.log"
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry with quoted success calls"
}

test_retry_skips_a_day_that_already_succeeded() {
    local case_dir
    case_dir=$(new_case)
    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry after success calls" || return 1
    assert_equals 1 "$(today_heading_count "${case_dir}/module/logs/session-summary.md")" \
        "headings after retry" || return 1
}

test_retry_publishes_a_day_that_failed() {
    local case_dir summary
    case_dir=$(new_case)
    run_session_summary "$case_dir" stdout-quota >/dev/null 2>&1 || return 1
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    summary="${case_dir}/module/logs/session-summary.md"
    assert_equals 2 "$(call_count "${case_dir}/calls")" "retry after failure calls" || return 1
    assert_contains "$summary" '- **stub**: 완료'
}

test_retry_that_fails_again_adds_no_second_failure_note() {
    local case_dir
    case_dir=$(new_case)
    run_session_summary "$case_dir" stdout-model >/dev/null 2>&1 || return 1
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" stdout-model >/dev/null 2>&1 || return 1

    assert_equals 2 "$(call_count "${case_dir}/calls")" "second failure calls" || return 1
    assert_equals 1 "$(grep -c '요약 실패' "${case_dir}/module/logs/session-summary.md")" \
        "failure notes" || return 1
}

test_retry_skips_success_after_rotate() {
    local case_dir
    case_dir=$(new_case)
    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    run_session_rotate "$case_dir" >/dev/null 2>&1 || return 1
    if [[ -e "${case_dir}/module/logs/session-summary.md" ]]; then
        printf '  precondition: rotate left the summary in place\n' >&2
        return 1
    fi
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry after rotate calls"
}

test_retry_skips_summary_whose_state_replace_failed() {
    local case_dir
    case_dir=$(new_case)
    mkdir "${case_dir}/module/state/unresolved-items.json"
    run_session_summary "$case_dir" >/dev/null 2>&1 && return 1
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry after state failure calls" || return 1
    assert_equals 1 "$(today_heading_count "${case_dir}/module/logs/session-summary.md")" \
        "headings after state failure" || return 1
}

test_retry_skips_empty_day_with_tracking_off() {
    local case_dir
    case_dir=$(new_case)
    : > "${case_dir}/stub-output"
    TEST_RESOLUTION_TRACKING=0 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    TEST_RESOLUTION_TRACKING=0 SANDBOX_SCRIPT_ARG=retry \
        run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry after empty day calls"
}

test_retry_ignores_success_of_another_day() {
    local case_dir
    case_dir=$(new_case)
    printf '[%s] 요약 추가 완료: earlier\n' "$(date -d yesterday +%Y-%m-%d)" \
        > "${case_dir}/module/logs/summary.log"
    SANDBOX_SCRIPT_ARG=retry run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_equals 1 "$(call_count "${case_dir}/calls")" "retry without a run today calls"
}

test_summary_defaults_to_this_server_and_says_so() {
    local case_dir summary heading
    case_dir=$(new_case)
    TEST_REMOTE_HOSTS_DEFAULT=1 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    summary="${case_dir}/module/logs/session-summary.md"
    assert_not_contains "${case_dir}/module/logs/summary.log" '원격 동기화' || return 1
    heading="## $(date +%Y-%m-%d) ($(date -d yesterday +%Y-%m-%d) ~ $(date +%Y-%m-%d))"
    assert_equals "$(printf '%s\n\n%s\n\n%s' "$heading" '> 이 서버 작업만 포함' '### 작업 내역')" \
        "$(grep -Fx -A4 "$heading" "$summary")" "scope line under the date" || return 1
}

test_summary_says_one_server_for_every_heading_form() {
    local case_dir today
    today=$(date +%Y-%m-%d)

    # 기간 없는 날짜 제목도 검증을 통과한다.
    case_dir=$(new_case)
    printf '%s\n' '---' '' "## ${today}" '' '### 작업 내역' '- **stub**: 완료' > "${case_dir}/stub-output"
    run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    assert_contains "${case_dir}/module/logs/session-summary.md" '> 이 서버 작업만 포함' || return 1

    case_dir=$(new_case)
    : > "${case_dir}/stub-output"
    TEST_RESOLUTION_TRACKING=0 run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    assert_contains "${case_dir}/module/logs/session-summary.md" '_(작업 없음)_' || return 1
    assert_contains "${case_dir}/module/logs/session-summary.md" '> 이 서버 작업만 포함' || return 1

    case_dir=$(new_case)
    printf '%s\n' '#!/bin/bash' 'exit 12' > "${case_dir}/rsync"
    chmod +x "${case_dir}/rsync"
    TEST_REMOTE_HOSTS=other-pc TEST_FAKE_PROGRAM=rsync \
        run_session_summary "$case_dir" >/dev/null 2>&1 || return 1
    assert_contains "${case_dir}/module/logs/session-summary.md" '> 이 서버 작업만 포함'
}

test_summary_with_synced_remote_does_not_claim_one_server() {
    local case_dir
    case_dir=$(new_case)
    printf '%s\n' '#!/bin/bash' 'exit 0' > "${case_dir}/rsync"
    chmod +x "${case_dir}/rsync"
    TEST_REMOTE_HOSTS=other-pc TEST_FAKE_PROGRAM=rsync \
        run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    assert_contains "${case_dir}/module/logs/summary.log" '원격 동기화 OK: other-pc' || return 1
    assert_contains "${case_dir}/module/logs/session-summary.md" '- **stub**: 완료' || return 1
    assert_not_contains "${case_dir}/module/logs/session-summary.md" '이 서버 작업만 포함'
}

test_summary_tracking_toggle_preserves_direct_append() {
    local case_dir summary
    case_dir=$(new_case)
    make_tracker_stub "$case_dir" always-fail
    printf '%s\n' '---' '' '## direct append sentinel' > "${case_dir}/stub-output"

    TEST_TRACKER_BASENAME=tracker-stub TEST_RESOLUTION_TRACKING=0 \
        run_session_summary "$case_dir" >/dev/null 2>&1 || return 1

    summary="${case_dir}/module/logs/session-summary.md"
    assert_equals 1 "$(call_count "${case_dir}/calls")" "disabled tracking calls" || return 1
    assert_contains "$summary" '## direct append sentinel' || return 1
    if [[ -e "${case_dir}/module/state/unresolved-items.json" ]]; then
        printf '  disabled tracking created resolution state\n' >&2
        return 1
    fi
}

test_summary_state_replace_failure_is_not_silent() {
    local case_dir exit_code summary
    case_dir=$(new_case)
    mkdir "${case_dir}/module/state/unresolved-items.json"

    run_session_summary "$case_dir" >/dev/null 2>&1
    exit_code=$?

    if [[ $exit_code -eq 0 ]]; then
        printf '  state replace failure returned success\n' >&2
        return 1
    fi
    summary="${case_dir}/module/logs/session-summary.md"
    assert_equals 1 "$(call_count "${case_dir}/calls")" "state replace failure calls" || return 1
    assert_contains "$summary" '- **stub**: 완료' || return 1
    assert_contains "${case_dir}/module/logs/summary.log" \
        'resolution state replace failed after summary append' || return 1
    if [[ ! -d "${case_dir}/module/state/unresolved-items.json" ]]; then
        printf '  damaged state target was unexpectedly replaced\n' >&2
        return 1
    fi
}

run_test() {
    local name=$1
    if "$name"; then
        printf 'PASS %s\n' "$name"
    else
        printf 'FAIL %s\n' "$name" >&2
        FAILURES=$((FAILURES + 1))
    fi
}

run_test test_cli_init_uses_non_generative_auth_status
run_test test_cli_init_serializes_overlapping_runs
run_test test_cli_init_classifies_timeout_without_generation
run_test test_cli_init_hard_kills_term_ignoring_process
run_test test_cli_init_trims_log_to_max_lines
run_test test_cli_init_falls_back_to_default_trim_on_invalid_config
run_test test_codex_init_summarizes_successful_session
run_test test_codex_init_records_reply_when_error_exits_zero
run_test test_codex_init_keeps_full_output_when_run_fails
run_test test_codex_init_falls_back_to_default_model
run_test test_codex_init_trims_log_to_max_lines
run_test test_summary_uses_one_bounded_low_effort_call
run_test test_summary_serializes_overlapping_runs
run_test test_summary_quota_creates_six_hour_backoff
run_test test_summary_auth_creates_six_hour_backoff
run_test test_summary_auth_backoff_is_anchored_to_run_start
run_test test_summary_classifies_real_quota_error_corpus
run_test test_summary_classifies_real_auth_error_corpus
run_test test_summary_records_stdout_errors_without_classifying
run_test test_summary_classifies_timeout
run_test test_summary_hard_kills_term_ignoring_process
run_test test_summary_rotate_waits_for_running_summary
run_test test_summary_recovers_open_item_from_latest_archive_after_rotate
run_test test_summary_rejects_invalid_tracking_config_before_rotate
run_test test_summary_selects_prior_archive_by_period_not_mtime
run_test test_summary_input_has_last_replies_and_no_internal_sessions
run_test test_summary_shortens_sessions_before_the_input_limit
run_test test_summary_keeps_sessions_after_a_broken_character
run_test test_summary_and_rotate_drop_old_and_closed_items
run_test test_rotate_copies_every_archive
run_test test_rotate_repairs_a_cut_off_copy
run_test test_rotate_succeeds_without_the_copy_disk
run_test test_summary_rejects_oversized_prompt_without_model_call
run_test test_summary_rejects_invalid_numeric_config_before_model_call
run_test test_summary_publishes_supported_resolution_and_state_once
run_test test_summary_downgrades_unsupported_resolution
run_test test_summary_prepare_failure_skips_model_and_publication
run_test test_summary_reconcile_failure_never_publishes_generated_output
run_test test_summary_publishes_when_model_adds_explanation
run_test test_summary_keeps_rejected_output_for_diagnosis
run_test test_summary_caps_logged_stdout
run_test test_summary_marks_failure_when_rejected_output_cannot_be_kept
run_test test_retry_skips_success_logged_after_unterminated_warning
run_test test_retry_ignores_success_text_quoted_in_log
run_test test_retry_skips_a_day_that_already_succeeded
run_test test_retry_publishes_a_day_that_failed
run_test test_retry_that_fails_again_adds_no_second_failure_note
run_test test_retry_skips_success_after_rotate
run_test test_retry_skips_summary_whose_state_replace_failed
run_test test_retry_skips_empty_day_with_tracking_off
run_test test_retry_ignores_success_of_another_day
run_test test_summary_defaults_to_this_server_and_says_so
run_test test_summary_says_one_server_for_every_heading_form
run_test test_summary_with_synced_remote_does_not_claim_one_server
run_test test_summary_tracking_toggle_preserves_direct_append
run_test test_summary_state_replace_failure_is_not_silent

if (( FAILURES > 0 )); then
    printf '%s test(s) failed\n' "$FAILURES" >&2
    exit 1
fi

printf 'ALL QUOTA-AWARE CRON TESTS PASSED\n'
