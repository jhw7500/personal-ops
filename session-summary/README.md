# session-summary

Claude Code·Codex 기록과 opencode SQLite에서 전일 세션을 긁어와 주간 요약을 누적하는 스크립트.

## 동작

- **요약 모드** (인자 없음): 어제 1일치 세션 검색 → 요약을 `logs/session-summary.md`에 append
  - 빈 결과(작업 없음)도 헤더만 기록하여 날짜 누락 방지 (`_(작업 없음)_`)
  - opencode 통합: `INCLUDE_OPENCODE=1` (기본값). DB는 read-only로 직접 읽음 — opencode 바이너리/토큰 미사용. `0`으로 끄면 opencode 세션을 뺀다
  - 이전 `미완료 항목`은 stable ID와 로컬 Git patch 근거를 대조하고, 검증된 경우에만
    resolution commit을 표시
  - Claude Code 세션마다 첫 메시지 300자와 마지막 답변의 끝 300자를 모델에 준다. 같은 문구로 여러 번
    시작한 세션은 한 줄로 묶고 가장 늦은 세션의 답변을 쓴다. claude-mem 내부 세션은 뺀다
  - 사용자가 직접 연 Codex 대화도 같은 형식으로 준다. 며칠째 이어 쓴 대화는 어제 주고받은 부분만 쓰고,
    어제 답변만 있었던 대화도 넣는다. 하위 에이전트, `codex exec` 자동 실행, Claude가 시킨 Codex 작업은 뺀다.
    이 서버의 `~/.codex/sessions`만 읽고 `INCLUDE_CODEX=0`으로 끈다
  - 입력이 한도(`SESSION_SUMMARY_MAX_INPUT_BYTES`)를 넘으면 마지막 답변을 150자로 줄이고, 그래도 넘으면
    답변을 뺀 다음 첫 메시지를 200자로 줄인다. 그래도 넘으면 모델을 부르지 않고 실패로 기록한다
  - 기본값은 이 서버의 세션만 요약하고 날짜 제목 아래에 `> 이 서버 작업만 포함`을 적는다.
    `REMOTE_HOSTS`에 호스트를 지정해 동기화에 성공한 날에는 이 줄을 적지 않는다
- **재시도 모드** (`retry` 인자): `logs/summary.log`에 오늘 요약을 저장한 기록이 있으면 모델을
  호출하지 않고 끝낸다. 없으면 요약 모드를 한 번 더 실행한다
  - 아침의 실패 표시는 지우지 않으므로, 재시도가 성공하면 실패 표시 아래에 같은 날짜의 요약이 붙는다
  - 수요일 09:00에 실패했다면 09:10 로테이트가 먼저 돌아 재시도 결과는 다음 주 파일에 들어간다
- **로테이트 모드** (`rotate` 인자): `logs/session-summary.md`를 `archive/summary-<지난수>_<이번화>.md`로 이동
  - 이동 전에 검증된 open item을 원래 `opened_on`과 stable ID로 새 active summary에 이월
  - 이동한 뒤 아카이브 전체를 `/opt/sda/backup/session-summary`에 복사한다. 디스크가 없거나 복사가
    실패하면 `logs/summary.log`에 `아카이브 사본 실패`를 남기고 로테이트는 계속한다
  - 다음 요약은 mtime이 아니라 파일명의 보고 종료일로 선택한 최신 archive도 검증 입력으로 사용

## 미완료 항목 resolution 추적

`resolution-tracker.py`는 이전 미완료 항목을 `state/unresolved-items.json`에 저장하고 다음
실행에서 후속 commit의 실제 patch를 확인한다. 모델은 준비된 후보 중 의미상 해결 commit을
고르지만, 최종 출력은 item ID·repository·SHA가 manifest와 정확히 일치할 때만 허용된다.
커밋 제목만 비슷하거나 Git 검증이 실패한 경우에는 해결 처리하지 않는다.

새 항목은 마지막 답변이 남은 일·확인할 일·사용자 결정 대기를 말한 경우에 하루 5건까지 더한다. 넘치면
`높`, `중`, `낮` 순으로 남기고 뺀 항목은 `logs/summary.log`에 적는다.

열린 항목은 다음 두 경우에 목록에서 빠진다. 지난 요약과 아카이브에는 그대로 남는다.

- 처음 적은 날부터 7일이 지났을 때. 해결된 항목이라는 뜻은 아니다
- `state/closed-items.txt`에 그 항목의 ID(`unresolved-…`)를 적었을 때. ID는 요약 파일에서 항목
  바로 아래 주석에 있다

표시 형식은 다음과 같다.

```text
- [ ] bps 배열 길이 불일치 — gstApp — 중
<!-- unresolved-id:unresolved-5a83e991f24b -->

- [ ] bps 배열 길이 불일치 — gstApp — 중 [검증 필요]
<!-- unresolved-id:unresolved-5a83e991f24b -->

- [x] bps 배열 길이 불일치 — gstApp [resolved by dc06098]
<!-- unresolved-id:unresolved-5a83e991f24b -->
```

HTML comment의 stable ID는 모델에 의미를 맡기지 않는 opaque 식별자이며 archive에도 남는다.
상태 파일이 summary append 뒤 교체되지 못하면 다음 실행이 이 marker와 Git 후보를 이용해
상태를 복구한다. 모델이 항목을 누락하거나 원문·숫자·단위·조수사·코드 심볼을 바꾸거나
등록되지 않은 SHA를 쓰면 원본 open 항목으로 되돌리고 `[검증 필요]`를 붙인다.
추적 도입 전의 marker 없는 항목과 이후 marker가 붙은 동일 항목이 함께 남아 있어도 stable ID로
한 번만 복구한다.

repository 후보는 당일 Claude Code/Codex/opencode context에 실제로 등장한 로컬 절대경로만
사용한다. `git rev-parse --show-toplevel`과 정확히 일치하고 project명이 repository basename과
유일하게 일치해야 한다. workspace 전체, 부모 디렉토리, remote repository는 검색하지 않는다.
후보 commit은 제목이 아니라 추가·삭제된 patch line의 item-specific token으로 선별한다.
따라서 제목이 일반적인 `chore`였던 `dc06098` 유형도 `bps` 같은 실제 변경 심볼로 찾을 수 있다.

실패는 모두 work item에 대해 fail-open, resolution에 대해 fail-closed다.

- repository 없음/중복, baseline divergence, Git timeout·오류·출력 초과: unresolved 유지
- manifest/state/model 출력 손상: unsupported completion 게시 금지
- prepare 실패: 모델을 호출하지 않고 기존 summary/state 유지
- 미완료 구간에 섞인 형식 밖의 줄: 그 줄만 빼고 저장. 내용은 `logs/summary.log`에, 뺀 줄 수는 요약에 기록.
  들여쓴 줄은 `- [ ] 내용 — 프로젝트 — 우선순위` 형식이 맞을 때만 항목으로 받고, `* [ ]`나
  체크박스 없는 목록은 뺀다. 새 `- [ ]` 항목은 우선순위 뒤에 붙은 설명만 떼고 받는다. 형식에 맞지 않는 줄이
  `- [x]`처럼 `- [ ]`가 아닌 `- [`로 시작하면 그날 출력을 거부한다
- 항목과 marker 사이에 설명 줄이 끼면 그 항목은 기존 항목을 다시 쓴 것으로 보고 빼고, 기존 항목을
  `[검증 필요]`로 남긴다
- 출력 전체를 감싼 코드 펜스는 벗기고 저장. 날짜 제목이 미완료 구간 안에 있거나, 코드 펜스의 한쪽만 그
  구간에 있거나, 감싼 펜스가 끝나는 줄을 하나로 정할 수 없으면 그날 출력을 거부한다
- reconcile 실패: 모델 출력은 게시하지 않고 명시적인 `other` 실패 summary만 기록. 거부된 출력은
  최근 1건을 `state/rejected-generated.md`에 보관

한 실행의 상한은 open item 100개, item당 후속 commit 200개, 후보 5개, item context 4 KiB,
전체 resolution context 32 KiB다. 후보는 전체가 16 KiB를 넘지 않는 만큼만 넣고, 모든 item의 기본
정보를 먼저 넣는다. resolved record는 중복 방지를 위해 최근 200개까지 상태에
보관하되 이후 open prompt에는 넣지 않는다. 이 context도 기존 전체 prompt 65,536-byte 상한에
포함되고 실행당 Claude 호출 횟수는 여전히 최대 1회다.

진단 시 `SESSION_SUMMARY_RESOLUTION_TRACKING=0`으로 tracker만 끌 수 있다. 이 모드는 기존
direct-append 동작을 사용하며 상태를 삭제하지 않는다. 주간보고를 만들 때는 session-summary의
resolved 표시만 신뢰하지 말고 Redmine 생성기의 최신 Git 대조를 최종 권위로 유지한다.

## AI 호출 예산과 backoff

- 실행당 모델 호출은 최대 1회이며 fallback 모델을 호출하지 않는다.
- 기본 모델/effort는 `haiku` / `low`다.
- 도구와 slash command를 비활성화하고 세션을 저장하지 않는다.
- 전체 프롬프트는 기본 65,536 bytes 이하로 제한한다. 실행은 180초 후 TERM,
  종료되지 않으면 5초 뒤 KILL해 하드 상한을 둔다.
- quota 오류와 인증 오류는 6시간 동안 `state/claude-backoff` marker로 재호출을 막는다. 09:00의 실패는
  15:10 재시도 전에, 15:10의 실패는 다음 날 09:00 전에 풀린다.
  만료 시각은 오류가 출력된 시점이 아니라 예약 실행 시작 시각을 기준으로 계산해 다음 날
  같은 시각의 cron을 불필요하게 건너뛰지 않는다.
- 실패는 `auth`, `quota`, `timeout`, `input-limit`, `other`로 로그와 요약 파일에 구분한다.
  분류에는 stderr만 쓴다. `claude --print`는 오류 문구를 stdout으로 내보내는 경우가 있어 앞 2,000바이트를
  로그에 남기되, 모델 본문이 섞일 수 있어 분류와 호출 보류에는 쓰지 않는다.
- `flock -n`으로 겹친 요약 실행은 모델을 추가 호출하지 않고 건너뛴다. 수요일 rotate는
  같은 lock을 기다린 뒤 실행해 진행 중인 요약 결과까지 해당 주 archive에 포함한다.

운영 기본값은 다음 환경변수로 명시적으로 덮어쓸 수 있다.

| 환경변수 | 기본값 |
|---|---:|
| `SESSION_SUMMARY_MODEL` | `haiku` |
| `SESSION_SUMMARY_EFFORT` | `low` |
| `SESSION_SUMMARY_MAX_INPUT_BYTES` | `65536` |
| `SESSION_SUMMARY_TIMEOUT_SECONDS` | `180` |
| `SESSION_SUMMARY_TIMEOUT_KILL_AFTER_SECONDS` | `5` |
| `SESSION_SUMMARY_QUOTA_BACKOFF_SECONDS` | `21600` |
| `SESSION_SUMMARY_AUTH_BACKOFF_SECONDS` | `21600` |
| `SESSION_SUMMARY_RESOLUTION_TRACKING` | `1` |
| `SESSION_SUMMARY_RESOLUTION_TRACKER` | `session-summary/resolution-tracker.py` |
| `SESSION_SUMMARY_ARCHIVE_COPY_DIR` | `/opt/sda/backup/session-summary` |
| `REMOTE_HOSTS` | 없음(이 서버만) |
| `INCLUDE_CODEX` | `1` |
| `CODEX_SESSIONS_DIR` | `~/.codex/sessions` |

## 크론

```cron
0 9 * * *    .../session-summary.sh           # 매일 09:00 요약 (어제 1일치)
10 9 * * 3   .../session-summary.sh rotate    # 수요일 09:10 로테이트
10 15 * * *  .../session-summary.sh retry     # 매일 15:10, 아침 요약이 저장되지 않은 날만 재실행
```

재시도가 15:10인 이유는 09:00의 quota·인증 오류가 거는 6시간 보류가 15:00에 끝나기 때문이다.

## 파일 레이아웃

```
session-summary/
├── session-summary.sh
├── resolution-tracker.py           # prepare/reconcile 검증 helper
├── logs/                          # gitignored
│   ├── session-summary.md         # 현재 주 누적 요약 (작업본)
│   └── summary.log                # 실행 로그
├── state/                         # gitignored
│   ├── claude-backoff             # quota/auth 다음 호출 허용 시각
│   ├── closed-items.txt           # 손으로 닫은 항목의 ID (필요할 때 직접 만듦)
│   ├── rejected-generated.md      # 검증에서 거부된 모델 출력 (최근 1건)
│   └── unresolved-items.json      # stable ID, repo/baseline, resolution 상태
└── archive/                       # gitignored, 로테이트 때 다른 디스크에 복사
    ├── summary-YYYY-MM-DD_YYYY-MM-DD.md  (주간 아카이브)
    └── .trash/                    # gitignored
```

## 아카이브 파일명 규칙

`summary-<FIRST>_<LAST>.md` — `FIRST`는 `date -d "7 days ago"` (지난 수요일), `LAST`는 `date -d "yesterday"` (이번주 화요일). 수요일 09:10 로테이트 기준이라 항상 7일 범위가 보장된다.

(예전 버전은 파일 내용의 grep으로 날짜를 추출해 1일짜리 파일명이 생기는 문제가 있었음 — 2026-04-22 개선)
