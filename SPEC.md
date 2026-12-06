# SPEC — 사내 지식·업무 위키 허브 (company-wiki-hub)

> **문서 상태**: 초안 v0.1 (구현 착수용)
> **대상 독자**: 구현 에이전트(Codex 등) + 검토자
> **관련 문서**: `AGENTS.md`(작업 지침·금지 사항·단계별 완료 조건)
> **범위**: Stage 1(CLI + SQLite + 로컬 마크다운 위키 + launchd 자동화) 전체 구현 사양. Stage 2(로컬 웹 대시보드)는 §16의 확장 골격만 정의하고 **이번 구현에서는 만들지 않는다.**

---

## 1. 목적과 한 줄 정의

회사 업무 도구(ClickUp · GitHub · Slack 등)의 **대화·태스크·이슈·결정 사항을 API로 증분 수집**해 로컬 SQLite에 원문 그대로 보관하고, **LLM이 분류·요약한 결과를 마크다운 위키에 근거 링크와 함께 증분 반영**하며, **평일 하루 두 번 자동으로 갱신**되는 개인용 올인원 업무 허브.

한 줄: **"사내 데이터는 내 맥북 밖으로 나가지 않고, 위키는 매일 스스로 최신이 된다."**

### 1.1 해결하려는 문제
- 정보가 ClickUp · Slack · GitHub · 메일에 흩어져 있어 "어제 뭐가 결정됐는지"를 매번 손으로 찾아야 한다.
- 검색은 되지만 **맥락(프로젝트·사람·결정 이력)** 으로 묶여 있지 않다.
- 요약을 LLM에 맡기면 **출처 없는 문장(환각)** 이 섞여 신뢰가 깨진다.

### 1.2 이 시스템이 하지 않는 일 (명시적 비목표)
- ❌ 어떤 도구에도 **쓰기·발송·댓글·상태 변경**을 하지 않는다(§3.2).
- ❌ 클라우드 동기화·웹 배포·다중 사용자 공유를 하지 않는다(Stage 2에서도 loopback 한정).
- ❌ 브라우저 쿠키·세션·화면 스크래핑으로 데이터를 얻지 않는다(§3.3).
- ❌ 회사 데이터를 외부 LLM에 **기본값으로** 보내지 않는다(§3.5, `llm.enabled=false`가 기본).
- ❌ 사람을 평가·순위화하는 문서를 만들지 않는다(§9.1).

### 1.3 단계 구분

| 단계 | 범위 | 완료 판정 |
|---|---|---|
| **Stage 1** (이번 작업) | CLI 수집기 + SQLite FTS5 + Obsidian 호환 마크다운 위키 + `launchd` 일일 자동화 + 다이제스트 | §14 수용 기준 전부 통과, 실데이터로 1주일 무인 운용 |
| **Stage 2** (다음) | 위 데이터를 읽는 로컬 웹 대시보드(`127.0.0.1` 한정), 위키 Q&A | §16 골격 확정 후 별도 SPEC |

---

## 2. 사용자 시나리오 (Stage 1 완료 시 실제로 되는 것)

1. **아침 09:30** — 잡이 돌아 Slack 12개 채널·ClickUp 3개 Space·GitHub 2개 저장소의 지난 12시간 변경분을 수집한다.
2. **같은 시각** — 새 항목만 분류되어 `wiki/01_Projects/payments.md`의 `## 결정` 블록에 한 줄이 추가된다.
   ```markdown
   - 2026-12-07 · **PG사 토스페이먼츠로 확정** — 12/17 런칭 전 반영. 결제 실패 로그는 별도 대시보드로 분리. ([Slack](https://yourcompany.slack.com/archives/C0123/p1765000000000100), [ClickUp](https://app.clickup.com/t/86a1b2c3))
   ```
3. **09:30** — `wiki/05_Daily_Digest/2026-12-07.md`에 "내게 온 것 / 내 담당 변경 / 결정 / 리스크 / 오늘 첫 3개"가 생성된다.
4. **낮** — Obsidian으로 `wiki/`를 열어 검색·백링크로 탐색하고, Claude Code/Codex에 `wiki/`만 읽혀 사내 맥락을 이해시킨다.
5. **19:30** — 같은 흐름이 한 번 더 돌아 하루 변경분이 마감된다. 실패한 소스는 다음 실행에서 자동 재시도된다.

---

## 3. 보안·권한 경계 (최우선 · 비협상)

이 절의 규칙은 성능·편의·일정보다 우선한다. 위반 소지가 있으면 구현을 멈추고 `AGENTS.md` §11에 따라 질문한다.

### S-1. 데이터는 로컬에만
- 원본 DB(`data/hub.db`), 위키(`wiki/`), 로그(`logs/`)는 **로컬 파일시스템에만** 존재한다.
- 개인 클라우드(개인 Notion·개인 Supabase·개인 Drive·S3), 메신저, 메일로 **어떤 형태로도 전송하지 않는다.** 업로드 코드·설정·플래그를 만들지 않는다.
- 저장 위치는 회사 지급 기기의 로컬 디스크. 외부 동기화 폴더(iCloud Drive, Dropbox 등) 안에 두지 않는다(`hub doctor`가 경고).

### S-2. 모든 커넥터는 Read-only
- 외부로 나가는 요청은 **`GET`/`HEAD`만** 허용한다. `POST`/`PUT`/`PATCH`/`DELETE`는 코드 경로에 존재하지 않아야 한다.
- 구현 강제: 커넥터는 `hub.http.ReadOnlyClient`만 사용하며, 이 클래스에는 `get()`/`head()` 외의 메서드가 **아예 정의되지 않는다**(§8.1). 테스트가 소스 AST를 스캔해 위반을 실패로 처리한다(§14 AC-6).
- Slack `chat.postMessage`, ClickUp `POST /task`, GitHub `POST /issues` 등은 **모킹·테스트 코드에도 넣지 않는다.**

### S-3. 정식 API 토큰만, 브라우저 세션 금지
- `Authorization` 헤더로 주입한 **정식 API 토큰만** 사용한다. 브라우저 쿠키·로컬 스토리지·세션 파일·비밀번호 저장소에서 자격 증명을 추출하지 않는다.
- 브라우저 자동화(Playwright/Selenium), DOM 스크래핑, 사내 화면 캡처 파싱을 수집 경로로 쓰지 않는다.

### S-4. 시크릿은 `.env`(또는 macOS Keychain)에만
- 토큰은 코드·설정 파일(`config.toml`)·테스트 픽스처·로그에 **절대 등장하지 않는다.**
- `.env`는 `.gitignore` 1순위, 파일 권한 `600`. `hub doctor`가 권한과 시크릿 유사 패턴을 점검한다.
- 선택: `HUB_TOKEN_SOURCE=keychain`이면 `security find-generic-password -s hub:<name> -w`로 읽는다(값을 로그에 남기지 않는다).

### S-5. LLM은 기본 꺼짐 + 사내 허용 엔드포인트만
- `llm.enabled=false`가 **기본값**이다. 이 상태에서도 파이프라인은 완전히 동작한다(§9.6 추출형 컴파일).
- 켤 때는 (a) 개인 API 키로 외부 SaaS를 쓰는 경우와 (b) 사내 게이트웨이·사내 호스팅 모델을 쓰는 경우를 구분하고, **둘 중 무엇이 허용되는지 서면 확인 후** `HUB_LLM_PROVIDER`·`HUB_LLM_BASE_URL`을 설정한다.
- LLM에 보내는 것은 **해당 실행에서 컴파일할 항목의 텍스트 일부**뿐이며, DB 전체·위키 전체·토큰·이메일 주소·전화번호를 보내지 않는다. 전송 전 `redaction` 규칙을 적용한다(§6.4).

### S-6. 수집 범위는 "내가 볼 수 있는 것"으로 제한
- Slack: 봇/사용자 토큰이 접근 가능한 채널만. **관리자 승인 없는 전사 수집·내보내기(export) API 우회를 시도하지 않는다.**
- ClickUp: 토큰 사용자가 속한 팀/스페이스만. GitHub: 지정한 `repos` 목록만(전체 org 순회 금지).
- DM·비공개 채널은 `include_private=true`를 **명시적으로** 켜야 수집한다(기본 false).

### S-7. 사규 확인 (구현 전에 사람이 할 일)
- 타인의 메시지를 로컬에 보관하는 행위가 사내 정책상 허용되는지, 보관 기간 제한이 있는지 확인한다. 확인 전에는 `retention_days`를 보수적으로(예: 90) 두고 `slack.enabled=false`로 시작한다.
- 확인 결과는 `README.md`의 "정책 확인 기록"에 날짜와 함께 남긴다(문서에 회사명·개인 실명은 쓰지 않는다).

### S-8. 저장 시 비밀값 마스킹
- 수집 본문에 `xoxb-…`, `ghp_…`, `sk-…`, `password=…` 형태가 있으면 `[REDACTED]`로 치환해 저장한다(`redaction.enabled=true` 기본). 원문 `raw_json`도 같은 규칙을 적용한다.

### S-9. 삭제·보존
- `hub purge`는 `--yes` 없이는 아무 행도 삭제하지 않는다. 삭제 전 `hub backup`을 자동 수행한다.
- 위키 파일은 수집 데이터 삭제와 무관하게 유지한다(사람이 검토한 지식이므로).

### S-10. 로그 위생
- 로그에 요청 헤더·토큰·메시지 전문을 남기지 않는다. URL은 남기되 쿼리스트링의 `token`·`code` 파라미터는 제거한다. 메시지 본문은 최대 200자 + 해시만.

---

## 4. 아키텍처

```
┌────────────────────────────── 회사 지급 macOS (로컬 전용) ──────────────────────────────┐
│                                                                                        │
│  launchd (평일 09:30 / 19:30)                                                          │
│      │                                                                                 │
│      ▼                                                                                 │
│  hub run-daily ──► ① sync ──► ② compile ──► ③ digest ──► ④ status                     │
│                      │            │              │                                     │
│   ┌──────────────────┘            │              └──► wiki/05_Daily_Digest/*.md        │
│   │  ReadOnlyClient(GET only)     │                                                     │
│   ▼                               ▼                                                     │
│  ClickUp / GitHub / Slack    Classifier(LLM 또는 추출형) ──► Patcher ──► wiki/**/*.md   │
│   │                               ▲                            │                       │
│   └──► items (원문+퍼머링크) ──────┘                       Validator(출처 검증)          │
│            │                                                  │                        │
│            └──► SQLite data/hub.db ◄── sync_cursors           └──► wiki/_review/       │
│                    └── items_fts (FTS5)                                                │
│                                                                                        │
│  Obsidian / Claude Code / Codex ──► wiki/ (읽기)                                       │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 4.1 컴포넌트 책임

| 컴포넌트 | 책임 | 하지 않는 일 |
|---|---|---|
| `sources/*` | 외부 API 읽기, 정규화된 `Record` 산출 | DB 쓰기, 파일 쓰기 |
| `sync` 엔진 | upsert, 커서 전진, 실패 격리, 스코프 루프 | 요약·분류 |
| `db` | 스키마·마이그레이션·쿼리 | HTTP |
| `compile.classifier` | 항목 배치 → 구조화된 `WikiEntry` 후보 | 파일 쓰기, URL 생성 |
| `compile.patcher` | 후보를 마크다운에 결정론적으로 반영, 백업 | 요약 생성 |
| `compile.validator` | 출처 링크·항목 키 검증, 격리 판정 | 재요약 시도 |
| `digest` | 날짜별 다이제스트 생성 | 위키 본문 수정 |
| `cli` | 인자 파싱, 종료 코드, 사람용 출력 | 비즈니스 로직 |

### 4.2 실행 순서와 실패 격리
- `run-daily`는 소스별로 독립 실행한다. 한 소스가 실패해도 나머지는 계속 진행하고 전체 종료 코드는 `2`(partial).
- `compile`은 `sync` 성공 여부와 무관하게 **DB에 쌓인 미컴파일 항목**을 대상으로 돈다.
- 어떤 단계든 예외는 `logs/*.jsonl`에 `run_id`와 함께 남고, 사람이 읽을 요약은 stderr 마지막 20줄에 남는다.

---

## 5. 저장소 구조와 위치

```
company-wiki-hub/
├── SPEC.md                      # 이 문서
├── AGENTS.md                    # 구현 지침
├── README.md                    # 설치·운영·정책 확인 기록
├── pyproject.toml               # uv / [project.scripts] hub = "hub.cli:main"
├── uv.lock
├── .env.example                 # 키 이름만, 값 없음
├── .gitignore
├── config.toml                  # 비밀값 없는 설정 (커밋 가능)
├── src/hub/
│   ├── cli.py                   # argparse 서브커맨드
│   ├── config.py                # pydantic-settings, .env 로딩
│   ├── db.py                    # 연결, PRAGMA, 마이그레이션, 쿼리
│   ├── models.py                # Record, WikiEntry, Cursor 등 pydantic 모델
│   ├── http.py                  # ReadOnlyClient, 재시도, 레이트리밋, 레드액션
│   ├── logging.py               # JSONL 구조화 로깅, run_id
│   ├── timeutil.py              # UTC/Asia-Seoul 변환, 워터마크 계산
│   ├── sync.py                  # 동기화 엔진
│   ├── sources/
│   │   ├── base.py              # Source 프로토콜, Scope, Record 변환 헬퍼
│   │   ├── clickup.py
│   │   ├── github.py
│   │   ├── slack.py
│   │   └── gworkspace.py        # Stage 2 슬롯: NotImplementedError만
│   ├── compile/
│   │   ├── classifier.py        # 배치 구성, LLM 호출, JSON 파싱/복구
│   │   ├── extractive.py        # LLM 없이 동작하는 추출형 컴파일러
│   │   ├── llm.py               # provider 어댑터 (openai-compatible/anthropic/none)
│   │   ├── patcher.py           # managed block 반영, 백업, 원자적 쓰기
│   │   ├── validator.py         # 출처·키 검증, 격리
│   │   └── templates.py         # 신규 페이지 템플릿
│   ├── digest.py
│   ├── search.py                # FTS 쿼리 빌더, LIKE 폴백
│   ├── doctor.py                # 환경·권한·FTS·시크릿 점검
│   └── maintenance.py           # backup, purge, reindex
├── scripts/
│   ├── run_daily.sh             # launchd 진입점(알림·로그 회전)
│   └── com.example.wikihub.daily.plist   # 템플릿
├── tests/
│   ├── conftest.py              # 네트워크 차단, 임시 DB, clock 주입
│   ├── fixtures/                # 실제 응답을 스크러빙한 JSON
│   └── test_*.py
├── data/                        # (gitignore) hub.db, backups/
├── wiki/                        # (gitignore) 마크다운 위키
└── logs/                        # (gitignore) 런 로그
```

### 5.1 `.gitignore` (필수 항목)
```
.env
.env.*
!.env.example
data/
wiki/
logs/
.cache/
*.db
*.db-wal
*.db-shm
__pycache__/
.venv/
.pytest_cache/
.ruff_cache/
.DS_Store
```
> `wiki/`와 `data/`를 저장소에서 제외하는 것은 S-1의 연장이다. 위키 이력이 필요하면 저장소가 아니라 `wiki/.hub-history/`(§9.5)로 관리한다.

### 5.2 저장 위치 규칙
- 저장소는 `~/dev/company-wiki-hub` 같은 **보호 폴더 밖** 경로를 권장한다.
- `~/Documents`, `~/Desktop`, `~/Downloads`에 두면 launchd 잡이 macOS TCC(개인정보 보호) 때문에 파일 접근에 실패할 수 있다. 그 경우 해당 실행 파일에 "전체 디스크 접근 권한"을 줘야 하며, `hub doctor`가 이 상황을 감지해 안내한다.

---

## 6. 설정

### 6.1 우선순위
`기본값 < config.toml < 환경변수(.env 포함) < CLI 플래그`

### 6.2 `config.toml` (비밀값 없음 · 커밋 가능)
```toml
[general]
data_dir        = "data"
wiki_dir        = "wiki"
log_dir         = "logs"
timezone        = "Asia/Seoul"
retention_days  = 365        # 0 = 무제한. 사규 확인 전에는 90 권장
overlap_minutes = 10         # 워터마크 안전 겹침(§8.2)
search_tokenizer = "trigram" # trigram(한국어 부분일치) | unicode61

[me]                          # 다이제스트의 "내 것" 판정 기준 (비밀 아님)
clickup_user_id = 0
github_login    = "your-login"
slack_user_id   = "U0000000000"
display_name    = "me"

[clickup]
enabled      = true
team_ids     = []            # 비우면 토큰이 접근 가능한 전체 팀
list_ids     = []            # 비우면 Space/Folder/List 전체 순회
backfill_days = 30
page_size    = 100           # API 최대 100
include_closed = true

[github]
enabled       = true
repos         = ["your-org/api", "your-org/web"]
backfill_days = 30
include_commits = true
include_pr_comments = true

[slack]
enabled       = false        # ENABLE_SLACK=true 로 켠다
workspace_url = ""           # 예: https://yourcompany.slack.com (있으면 퍼머링크 구성)
channels      = []           # 비우면 토큰이 볼 수 있는 채널 전체
include_private = false
include_threads = true
max_threads_per_run = 200
backfill_days = 14
ignore_subtypes = ["channel_join", "channel_leave", "channel_topic", "channel_purpose", "channel_name"]

[llm]
enabled       = false        # 기본 꺼짐 (§3.5)
provider      = "none"       # none | openai-compatible | anthropic
model         = ""
base_url      = ""           # 사내 게이트웨이
max_input_chars = 48000
batch_items   = 40
temperature   = 0.0
timeout_s     = 90

[compile]
max_batches_per_run = 20
review_confidence_below = 0.6
allow_new_pages = true
history_keep = 20            # wiki/.hub-history 스냅샷 보관 수

[redaction]
enabled  = true
replacement = "[REDACTED]"
patterns = [
  "xox[abprs]-[A-Za-z0-9-]{10,}",
  "gh[pousr]_[A-Za-z0-9]{20,}",
  "github_pat_[A-Za-z0-9_]{20,}",
  "sk-[A-Za-z0-9]{20,}",
  "(?i)(password|passwd|secret|token)\\s*[:=]\\s*\\S+",
]

[launchd]
label        = "com.example.wikihub.daily"
morning      = "09:30"
evening      = "19:30"
weekdays_only = true
```

### 6.3 환경변수 (`.env` / launchd / Keychain)

| 이름 | 필수 | 설명 |
|---|---|---|
| `CLICKUP_API_TOKEN` | ClickUp 사용 시 | `pk_`로 시작하는 개인 토큰. 헤더는 `Authorization: {token}` (**Bearer 접두사 없음**) |
| `GITHUB_TOKEN` | GitHub 사용 시(선택) | fine-grained PAT. 없으면 `gh auth token` 결과를 사용 |
| `SLACK_TOKEN` | Slack 사용 시 | `xoxb-`(Bot) 또는 `xoxp-`(User). `Authorization: Bearer {token}` |
| `ENABLE_SLACK` | — | `true`면 `[slack].enabled`를 덮어쓴다 |
| `HUB_LLM_API_KEY` | LLM 사용 시 | 게이트웨이/제공자 키 |
| `HUB_LLM_PROVIDER` / `HUB_LLM_MODEL` / `HUB_LLM_BASE_URL` | — | `config.toml`의 `[llm]`을 덮어쓴다(사내 게이트웨이 주입용) |
| `HUB_LOG_LEVEL` | — | `DEBUG|INFO|WARN|ERROR` (기본 INFO) |
| `HUB_TOKEN_SOURCE` | — | `env`(기본) 또는 `keychain` |
| `HUB_OFFLINE` | — | `1`이면 모든 외부 호출 대신 `tests/fixtures` 재생. **운영에서 쓰지 않는다** |

### 6.4 레드액션 규칙
- `redaction.patterns`는 수집 시점(`items.body`·`raw_json`)과 로그 기록 시점에 각각 적용한다.
- 치환 결과가 원문과 다르면 `items.raw_json`에 `"_redacted": true`를 남긴다(운영 추적용, 값은 남기지 않는다).

---

## 7. 데이터 모델 (SQLite)

### 7.1 PRAGMA 및 마이그레이션
```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous  = NORMAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;
```
- 마이그레이션은 `db.py`의 순번 리스트(`MIGRATIONS: list[str]`)로 관리하고, `schema_meta`의 `schema_version`으로 현재 버전을 기록한다. `hub init`과 모든 명령 시작 시 필요 시 적용한다.
- 스키마 변경은 **추가만** 한다(`ALTER TABLE ... ADD COLUMN`). 컬럼 삭제·타입 변경 금지.

### 7.2 DDL
```sql
CREATE TABLE IF NOT EXISTS schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS items (
  item_id            INTEGER PRIMARY KEY,          -- FTS content_rowid
  item_key           TEXT    NOT NULL UNIQUE,      -- '{source}:{kind}:{native_id}'
  source             TEXT    NOT NULL CHECK (source IN ('clickup','github','slack','gworkspace')),
  kind               TEXT    NOT NULL,              -- task|comment|issue|pr|issue_comment|review_comment|commit|message|reply
  native_id          TEXT    NOT NULL,
  parent_key         TEXT,                          -- 댓글/답글 → 부모 item_key
  container_id       TEXT,                          -- list_id | 'owner/repo' | channel_id
  container_name     TEXT,
  title              TEXT    NOT NULL DEFAULT '',
  author_id          TEXT,
  author_name        TEXT,
  body               TEXT    NOT NULL DEFAULT '',   -- 원문(마크업 유지)
  body_text          TEXT    NOT NULL DEFAULT '',   -- 정규화 평문(검색·LLM 입력용)
  body_format        TEXT    NOT NULL DEFAULT 'text', -- text|markdown|slack_mrkdwn
  permalink          TEXT,                          -- 원문 퍼머링크
  permalink_verified INTEGER NOT NULL DEFAULT 0,    -- 1=API가 준 URL, 0=구성한 URL
  url_origin         TEXT,                          -- api | constructed
  assignee_ids       TEXT    NOT NULL DEFAULT '[]', -- JSON 배열
  source_state       TEXT,                          -- status/state/subtype 등
  created_at         TEXT,                          -- ISO8601 UTC (예: 2026-12-07T00:12:03Z)
  updated_at         TEXT,
  first_seen_at      TEXT    NOT NULL,
  fetched_at         TEXT    NOT NULL,
  raw_json           TEXT,                          -- 레드액션 적용된 원본 응답(부분)
  content_hash       TEXT    NOT NULL,              -- sha256(source|kind|native_id|title|body_text)
  compiled_hash      TEXT,                          -- 마지막으로 위키에 반영된 content_hash
  compile_status     TEXT    NOT NULL DEFAULT 'pending', -- pending|ok|review|skipped|failed
  compiled_at        TEXT,
  UNIQUE (source, kind, native_id)
);

CREATE INDEX IF NOT EXISTS idx_items_source_updated ON items(source, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_container      ON items(container_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_parent         ON items(parent_key);
CREATE INDEX IF NOT EXISTS idx_items_created        ON items(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_items_pending        ON items(compile_status, compiled_hash);

CREATE TABLE IF NOT EXISTS sync_cursors (
  source       TEXT NOT NULL,
  scope        TEXT NOT NULL,        -- 'team:123' | 'list:456' | 'repo:owner/repo' | 'channel:C123'
  cursor_kind  TEXT NOT NULL,        -- 'watermark' | 'page' | 'etag'
  cursor_value TEXT,                 -- 워터마크: ISO8601 UTC / 페이지: 불투명 토큰 / etag
  state        TEXT NOT NULL DEFAULT '{}',  -- JSON: {"page":3,"ts":"1765...","threads_done":["1765.1"]}
  last_run_id  TEXT,
  last_run_at  TEXT,
  last_status  TEXT,                 -- ok|partial|error
  last_error   TEXT,
  PRIMARY KEY (source, scope, cursor_kind)
);

CREATE TABLE IF NOT EXISTS wiki_updates (       -- 위키 반영 감사 로그 = 멱등성 키 저장소
  update_id    INTEGER PRIMARY KEY,
  run_id       TEXT NOT NULL,
  page_path    TEXT NOT NULL,        -- 'wiki/01_Projects/payments.md'
  section_id   TEXT NOT NULL,        -- 'decisions' 등 managed block 키
  entry_id     TEXT NOT NULL,        -- sha256(page|section|정렬된 item_keys|headline)[:16]
  action       TEXT NOT NULL,        -- create_page|append_entry|update_entry|quarantine
  item_keys    TEXT NOT NULL,        -- JSON 배열
  content_hash TEXT NOT NULL,
  applied_at   TEXT NOT NULL,
  UNIQUE (page_path, section_id, entry_id)
);

CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(
  title,
  body_text,
  content      = 'items',
  content_rowid = 'item_id',
  tokenize     = 'trigram'
);

CREATE VIEW IF NOT EXISTS v_items_pending_compile AS
SELECT *
FROM items
WHERE compile_status IN ('pending','failed')
   OR compiled_hash IS NULL
   OR compiled_hash <> content_hash;
```

### 7.3 인덱스 동기화 방식 (의도적 단순화)
- FTS는 **동기화 실행 종료 시 1회 `rebuild`** 한다: `INSERT INTO items_fts(items_fts) VALUES('rebuild');`
- 근거: 트리거 기반 증분 유지보다 버그 표면이 작고, 10만 건 규모에서 rebuild는 1~2초 수준이다. rebuild가 2초를 넘기면 트리거 방식으로 전환한다(그때 `SPEC-2`로 기록).
- `hub reindex`는 수동 rebuild. FTS5 또는 `trigram` 토크나이저가 없는 SQLite면 `hub init`이 **명확한 오류로 중단**하고 `unicode61` 대체 설정을 안내한다.
- **`trigram`의 제약(로컬 검증 결과)**: 질의가 3자 미만이면 MATCH 결과가 0건이다. 실제 SQLite 3.46.1에서 확인한 값:
  - `MATCH '"결제"'`(2자) → **0건**, `MATCH '"결제가"'`(3자) → 해당 항목 1건, `MATCH '"토스페이먼츠"'` → 1건, `MATCH '"실패 로그"'` → 1건(공백 포함 구문 일치).
  - 즉 한국어에서 **2자 질의는 예외가 아니라 흔한 경우**이므로 `search.py`는 2자 이하를 **항상 `LIKE '%q%'` 폴백**으로 처리한다(§11.7). 폴백은 정확하지만 스캔이므로 10만 건 기준 300ms 이내를 목표로 하고, 이를 넘으면 문서별 토큰 테이블(별도 trigram 보조 인덱스)을 추가한다.

### 7.4 시각 규칙
- DB 저장은 **모두 UTC ISO8601(`...Z`)**. 표시·파일명·다이제스트 날짜만 `Asia/Seoul`.
- naive datetime 금지. `datetime.now(UTC)`만 사용.
- ClickUp은 unix **밀리초**, Slack은 unix **초.마이크로초 문자열**, GitHub는 ISO8601 — `timeutil.py`의 변환 함수 3개로만 변환한다.

---

## 8. 커넥터 사양

### 8.1 공통 계약

```python
# http.py — 이것이 유일한 외부 호출 통로다
class ReadOnlyClient:
    def get(self, url: str, *, params: dict | None = None,
            headers: dict | None = None, timeout: float | None = None) -> httpx.Response: ...
    def head(self, url: str, **kw) -> httpx.Response: ...
    # post / put / patch / delete / request 는 정의하지 않는다.
```

- 모든 호출은 `httpx.Client`를 재사용(커넥션 풀)하고, `follow_redirects=False`.
- **재시도**: `429`, `500`, `502`, `503`, `504`, 연결 오류에 대해 최대 5회. 대기 시간은 `Retry-After`(초) → 없으면 지수 백오프 `min(2**n + jitter, 60)`.
- **레이트리밋 선제 제어**: 소스별 최소 요청 간격(ClickUp 0.65초 = 100/min, Slack 1.0초/메서드, GitHub 0.1초). `sleep`은 주입 가능한 `Clock.sleep()`으로 호출해 테스트에서 실제로 기다리지 않는다.
- **소진 감지**: GitHub `x-ratelimit-remaining: 0`이면 `x-ratelimit-reset`까지 기다리지 않고 **해당 소스를 `partial`로 종료**하고 다음 실행에 맡긴다(1시간 sleep 금지).
- **응답 검증**: `Content-Type`/스키마 불일치는 재시도 없이 `SourceError(transient=False)`.
- **절대 금지**: 토큰을 쿼리스트링에 넣기, 로그에 Authorization 헤더 남기기.

```python
# sources/base.py
class Scope(BaseModel):
    source: str
    scope_id: str            # 'list:456', 'repo:owner/name', 'channel:C123'
    label: str               # 사람이 읽을 이름
    meta: dict = {}

class Record(BaseModel):     # 정규화 결과 (DB 매핑 전)
    source: str
    kind: str
    native_id: str
    parent_native_id: str | None = None
    container_id: str | None = None
    container_name: str | None = None
    title: str = ""
    author_id: str | None = None
    author_name: str | None = None
    body: str = ""
    body_text: str = ""
    body_format: str = "text"
    permalink: str | None = None
    url_origin: str = "constructed"
    assignee_ids: list[str] = []
    source_state: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    raw: dict = {}

class Source(Protocol):
    name: str
    def enabled(self) -> bool: ...
    def scopes(self) -> list[Scope]: ...
    def iter_records(self, scope: Scope, window: Window, resume: dict) -> Iterator[Record]: ...
```

### 8.2 워터마크·증분 규칙 (전 소스 공통, 반드시 지킬 것)

```
run_started_at = utcnow()
window_start   = cursor_value(있으면) 또는 (run_started_at - backfill_days)
window_start   = window_start - overlap_minutes        # 늦게 도착한 변경 대비
window_end     = run_started_at
성공 시 저장    = cursor_value := run_started_at        # 절대 max(updated_at)을 쓰지 않는다
```

- **`max(updated_at)`을 커서로 쓰지 않는 이유**: 실행 중 새로 갱신된 항목이 커서를 앞질러 가면 다음 실행에서 그 사이 구간을 건너뛴다. 실행 시작 시각을 워터마크로 삼고 겹침 구간을 두면 누락이 없다.
- 같은 구간을 두 번 실행해도 `UNIQUE(source, kind, native_id)` + upsert로 **중복 0건**이다.
- 페이지 단위 실패 시 `state.page`(또는 `next_cursor`)를 저장하고 워터마크는 전진시키지 않는다. 재개 토큰이 2회 실행보다 오래되면 폐기하고 구간 전체를 다시 읽는다(upsert가 멱등이므로 안전).
- upsert 규칙:
  ```sql
  INSERT INTO items (...) VALUES (...)
  ON CONFLICT(source, kind, native_id) DO UPDATE SET
    title=excluded.title, body=excluded.body, body_text=excluded.body_text,
    permalink=COALESCE(excluded.permalink, items.permalink),
    assignee_ids=excluded.assignee_ids, source_state=excluded.source_state,
    created_at=COALESCE(items.created_at, excluded.created_at),
    updated_at=excluded.updated_at, fetched_at=excluded.fetched_at,
    raw_json=excluded.raw_json, content_hash=excluded.content_hash;
  ```
  `content_hash`가 동일하면 `fetched_at` 외에는 갱신하지 않아도 되지만, 단순화를 위해 항상 upsert한다(부수 효과 없음).
- `content_hash` 계산 대상: `source|kind|native_id|title|body_text`(정규화: 연속 공백 1칸, CRLF→LF, 앞뒤 공백 제거, 레드액션 적용 후).

### 8.3 ClickUp

**인증**: `Authorization: {CLICKUP_API_TOKEN}` — `pk_` 개인 토큰, **Bearer 접두사 없음**. (출처: developer.clickup.com/docs/authentication)

**스코프 열거 순서**
1. `GET /api/v2/team` → teams
2. `GET /api/v2/team/{team_id}/space?archived=false`
3. `GET /api/v2/space/{space_id}/folder?archived=false`
4. `GET /api/v2/space/{space_id}/list?archived=false`, `GET /api/v2/folder/{folder_id}/list?archived=false`
5. `list_ids`가 설정되어 있으면 2~4를 건너뛰고 그 목록만 사용

**항목 수집**
| 대상 | 엔드포인트 | 매핑 |
|---|---|---|
| Task | `GET /api/v2/list/{list_id}/task?date_updated_gt={ms}&include_closed=true&subtasks=true&include_markdown_description=true&order_by=updated&reverse=true&page={n}` | `kind=task`, `native_id=task.id`, `container_id=list_id`, `title=task.name`, `body=markdown_description ?? description`, `body_text=본문 평문 변환`, `permalink=task.url`, `url_origin=api`, `source_state=status.status`, `assignee_ids=assignees[].id` |
| Comment | `GET /api/v2/task/{task_id}/comment` (페이지네이션: `start`, `start_id`) | `kind=comment`, `parent_key='clickup:task:{task_id}'`, `body=comment_text`, `permalink={task.url}?comment={comment.id}`, `url_origin=constructed` |

- 응답에 `url`이 있으면 그대로 쓴다(`permalink_verified=1`). 없으면 구성하고 `0`.
- `page_size`는 최대 100(API 상한). `has_more=false`까지 반복.
- 레이트리밋: Free/Unlimited/Business **100 req/min**, Business Plus 1,000, Enterprise 10,000 → 429 + `X-RateLimit-Remaining`/`X-RateLimit-Reset`(unix ts). 기본 최소 간격 0.65초.
- `date_updated_gt`는 **unix 밀리초**. `include_closed=true`가 없으면 완료 태스크가 빠지므로 반드시 넣는다.
- 댓글은 Task를 읽을 때마다 전체를 다시 받아 upsert한다(`date_updated_gt`가 댓글에 적용되지 않음). 비용 절감을 위해 최근 30일 내 갱신된 Task만 댓글을 조회하는 설정 `comments_for_days`(기본 30)를 둔다.

### 8.4 GitHub

**인증**: `GITHUB_TOKEN`(fine-grained PAT) 우선, 없으면 `gh auth token` 결과 사용(없으면 명확한 오류). 헤더 `Accept: application/vnd.github+json`.

**권장 PAT 권한(읽기 전용)**: `Contents: Read`, `Issues: Read`, `Pull requests: Read`, `Metadata: Read`. 그 외 권한은 요청하지 않는다(문서에 권장 사항으로 기재).

| 대상 | 엔드포인트 | 비고 |
|---|---|---|
| Issue/PR 본문 | `GET /repos/{owner}/{repo}/issues?state=all&sort=updated&direction=asc&since={ISO}&per_page=100&page={n}` | `since` = ISO8601(Z). `pull_request` 키가 있으면 `kind=pr`, 없으면 `kind=issue`. **PR도 이 엔드포인트에 포함된다** |
| Issue 코멘트 | `GET /repos/{owner}/{repo}/issues/{number}/comments?since={ISO}&per_page=100&page={n}` | `kind=issue_comment`, `parent_key='github:issue:{repo}#{number}'` |
| PR 리뷰 코멘트 | `GET /repos/{owner}/{repo}/pulls/{number}/comments?per_page=100&page={n}` | `kind=review_comment`. `since` 미지원 → `updated_at` 클라이언트 필터 |
| 커밋 | `GET /repos/{owner}/{repo}/commits?since={ISO}&per_page=100&page={n}` (기본 브랜치) | `kind=commit`, `title=commit.message 첫 줄`, `body=전체 메시지`, `permalink=html_url` |

- 퍼머링크는 모두 응답의 `html_url`(`permalink_verified=1`, `url_origin=api`).
- `since`가 없는 목록(`pulls`, `pulls/{n}/comments`)은 `sort=updated&direction=desc`로 받아 `updated_at < window_start`가 나오면 **그 페이지에서 중단**한다.
- 레이트리밋: 인증 시 5,000 req/h, 2차 레이트리밋(동시성·분당) 별도. `x-ratelimit-remaining`/`x-ratelimit-reset` 사용, `403`/`429` + `retry-after` 대응.
- 저장소 `repos`가 비어 있으면 GitHub 커넥터는 비활성으로 동작하고 `hub doctor`가 안내한다.

### 8.5 Slack

**활성 조건**: `[slack].enabled=true` 또는 `ENABLE_SLACK=true`. 토큰 없으면 명확한 오류 후 해당 소스만 skip.

**인증/스코프**: `Authorization: Bearer {SLACK_TOKEN}`. 최소 스코프(읽기 전용만):
`channels:read`, `channels:history`, `groups:read`, `groups:history`, `users:read`, `team:read`.
선택: `im:history`, `mpim:history`(DM 수집을 명시적으로 허용한 경우에만).
**쓰기 스코프(`chat:write`, `files:write` 등)는 요청하지 않는다.**

**수집 절차**
1. `GET https://slack.com/api/conversations.list?types=public_channel,private_channel&exclude_archived=true&limit=200&cursor=…` (Tier 2)
   - `include_private=false`면 `types=public_channel`.
   - `[slack].channels`가 있으면 그 ID만.
2. `GET https://slack.com/api/conversations.history?channel={id}&oldest={unix}&latest={unix}&inclusive=false&limit=200` (Tier 3: 50+/min)
   - `oldest`/`latest`는 **초.마이크로초 문자열**(`"1765000000.000100"`).
   - `oldest`와 같은 ts의 메시지는 기본 제외 → `inclusive`는 쓰지 않고 겹침 구간으로 보완한다.
   - `has_more` 동안 `response_metadata.next_cursor`로 반복. `limit` 최대 999지만 200 권장.
3. 스레드: `thread_ts == ts`이고 `reply_count > 0`인 부모에 대해
   `GET /api/conversations.replies?channel={id}&ts={thread_ts}&oldest={커서}&limit=200`.
   - 실행당 `max_threads_per_run`(기본 200)까지만. 남은 스레드는 `state.threads_pending`에 쌓아 다음 실행에서 처리.
4. 사용자 이름: `users.info`(Tier 4) 결과를 실행 내 메모리 캐시. 호출 수를 줄이기 위해 `users.list` 1회 페이지네이션으로 캐시를 먼저 채운다.

**정규화**
| Slack | items |
|---|---|
| message | `kind=message`, `native_id=ts`, `container_id=channel_id`, `body=text`(raw mrkdwn), `body_format=slack_mrkdwn` |
| thread reply | `kind=reply`, `parent_key='slack:message:{channel}:{thread_ts}'` |
| 퍼머링크 | `workspace_url`이 있으면 `{workspace_url}/archives/{channel}/p{ts_without_dot}`(답글은 `?thread_ts={parent}&cid={channel}`), `url_origin=constructed` |
| 퍼머링크(대체) | `workspace_url`이 없으면 `chat.getPermalink`(실행 내 캐시), `url_origin=api` |
| `subtype` | `ignore_subtypes`에 포함되면 저장하지 않는다 |

**mrkdwn → 평문 변환(`body_text`)**: `<@U123>`→`@이름`, `<#C123|일반>`→`#일반`, `<https://x|라벨>`→`[라벨](https://x)`, `*굵게*`→`굵게`, 연속 개행 정리. 변환 규칙은 `sources/slack.py`에 순수 함수로 두고 단위 테스트한다.

**레이트리밋**: Tier 3 = 50+/min. `429` + `Retry-After`(초) → 해당 메서드만 대기 후 재시도. 메서드 단위로 최소 1.0초 간격.

**알려진 한계(문서화 필수)**: Slack은 **편집된 과거 메시지를 증분으로 돌려주지 않는다**(ts가 바뀌지 않음). 보완은 `hub sync --source slack --full --days 7` 주 1회 재스캔으로 하고, `content_hash`가 달라진 항목만 다시 컴파일한다. 삭제된 메시지는 감지되지 않으므로 `hub reconcile --source slack`(수동, 삭제 표시만)로 다룬다.

### 8.6 Google Workspace (Stage 2 슬롯)
- `sources/gworkspace.py`에 `Source` 구현 골격만 두고 `enabled()`가 항상 `False`, `scopes()`는 `NotImplementedError`.
- Stage 2에서 Gmail `messages.list`(`q=after:…`)와 Calendar `events.list`(`updatedMin=…`)를 붙인다. **Stage 1에서 구현하지 않는다.**

---

## 9. 위키 구조와 컴파일러

### 9.1 폴더·문서 규칙

```
wiki/
├── 00_Inbox/            # 분류 실패·저신뢰 항목의 임시 보관(사람이 옮긴다)
├── 01_Projects/         # 프로젝트/기능 단위  (예: payments.md, onboarding.md)
├── 02_Systems/          # 서비스 구조·배포·장애·트러블슈팅
├── 03_People_Teams/     # 팀·역할별 요구사항/맥락  (사람 평가 금지)
├── 04_Decisions/        # 결정 타임라인(전사·도메인 단위)
├── 05_Daily_Digest/     # 날짜별 다이제스트 YYYY-MM-DD.md
├── _review/             # 검증 실패·저신뢰 후보 격리(날짜별)
├── _templates/          # 신규 페이지 템플릿
└── .hub-history/        # 수정 전 스냅샷(보관 20개)
```

- 파일명은 `snake_case.md`, 페이지 상단 front matter 고정:
  ```markdown
  ---
  hub_id: 01_Projects/payments
  title: 결제
  updated_at: 2026-12-07T00:30:00Z
  sources: [slack, clickup, github]
  ---
  ```
- **사람이 쓴 구역과 기계가 쓴 구역을 분리한다.** 기계 구역은 아래 마커 사이에만 쓴다.
  ```markdown
  <!-- hub:auto:begin section=decisions -->
  ...기계 작성 영역...
  <!-- hub:auto:end -->
  ```
  마커 밖 텍스트는 어떤 경우에도 수정·삭제하지 않는다.
- 문서 제목/폴더에 **개인 평가·감정·추측**을 넣지 않는다. `03_People_Teams`는 "요구사항·맥락"만 담는다.

### 9.2 화면 예시 (완성형)
```markdown
---
hub_id: 01_Projects/payments
title: 결제
updated_at: 2026-12-07T12:30:00Z
sources: [slack, clickup, github]
---

# 결제

## 현재 상태
<!-- hub:auto:begin section=status -->
- 2026-12-07 · **PG사 토스페이먼츠로 확정** — 12/17 런칭 전 반영. ([Slack](https://yourcompany.slack.com/archives/C0123/p1765000000000100))
<!-- hub:auto:end -->

## 결정
<!-- hub:auto:begin section=decisions -->
- 2026-12-07 · **PG사 토스페이먼츠로 확정** — 결제 실패 로그는 별도 대시보드로 분리. ([ClickUp](https://app.clickup.com/t/86a1b2c3))
<!-- hub:auto:end -->

## 열린 질문
<!-- hub:auto:begin section=questions -->
- 2026-12-06 · 정산 배치 주기(일 1회 vs 시간 1회) 미정. ([Slack](https://yourcompany.slack.com/archives/C0999/p1764900000000200))
<!-- hub:auto:end -->

## 메모
(사람이 자유롭게 작성 — 기계가 건드리지 않음)
```

### 9.3 분류 계약 (LLM)

**입력** (배치 1회, `batch_items` 기본 40개):
```json
{
  "entries": [
    {"key": "slack:message:C0123:1765000000.000100", "source": "slack", "kind": "message",
     "container": "#payments", "author": "홍길동", "updated_at": "2026-12-07T01:20:00Z",
     "text": "토스페이먼츠로 가는 걸로 확정했습니다. 12/17 전까지 반영해주세요."}
  ]
}
```

**출력 스키마** (pydantic `WikiEntry`)
```json
{
  "wiki_entries": [
    {
      "page": "01_Projects/payments",
      "section": "decisions",
      "kind": "decision",
      "headline": "PG사 토스페이먼츠로 확정",
      "summary": "12/17 런칭 전 반영하기로 함. 결제 실패 로그는 별도 대시보드로 분리.",
      "item_keys": ["slack:message:C0123:1765000000.000100"],
      "owners": ["홍길동"],
      "confidence": 0.82,
      "needs_review": false
    }
  ]
}
```

**모델**
```python
class WikiEntry(BaseModel):
    page: str                      # '01_Projects/payments' 형식, 위험 문자 금지
    section: Literal["status","decisions","questions","risks","tasks","notes"]
    kind: Literal["decision","task","risk","fact","question","update"]
    headline: str = Field(max_length=80)
    summary: str = Field(max_length=300)
    item_keys: list[str] = Field(min_length=1)
    owners: list[str] = []
    confidence: float = Field(ge=0, le=1)
    needs_review: bool = False
```

**프롬프트 규칙(시스템 메시지에 고정)**
1. **URL을 절대 쓰지 않는다.** 출처는 `item_keys`로만 표시한다. (퍼머링크는 프로그램이 붙인다.)
2. 입력에 없는 사실·수치·날짜·이름을 만들지 않는다. 불확실하면 `needs_review=true`.
3. `summary`는 입력 텍스트의 표현을 유지하고, 해석이 필요하면 "~로 보임"처럼 단정하지 않는다.
4. `headline`은 한 줄, 80자 이내, 한국어. `summary`는 300자 이내.
5. 항목이 어느 페이지에도 속하지 않으면 `page="00_Inbox"`, `section="notes"`.
6. 사람에 대한 평가·감정·평판은 쓰지 않는다.

**호출 규약**
- `temperature=0`, `max_tokens` 상한 설정, `response_format=json_schema`(지원 시) 또는 "JSON만 출력" 지시.
- 파싱 실패 시 **1회만** 복구 요청(오류 메시지 + 원출력). 두 번째 실패면 해당 배치를 `_review/`로 격리(`compile_status='review'`).
- 배치 입력은 `max_input_chars`로 자르지 않고 **항목 단위로 나눈다**(문장 중간 절단 금지).
- 결과 캐시: `.cache/llm/{sha256(배치 입력)}.json` — 같은 입력은 재호출하지 않는다(멱등성·비용).

### 9.4 출처 검증 (환각 차단의 핵심)

LLM이 URL을 만들 수 없게 **구조적으로** 막고, 사후에 **세 겹**으로 검증한다.

| 단계 | 검사 | 실패 시 |
|---|---|---|
| V1 | `item_keys`가 1개 이상이고, 모두 이번 배치(또는 DB)에 존재 | 항목 격리 + 로그 `reason=unknown_item_key` |
| V2 | `summary`/`headline`에 `http://`·`https://`·`](` 패턴이 없음 | 격리 `reason=model_emitted_url` |
| V3 | 렌더링된 줄마다 최소 1개의 `](http…)` 링크가 있고, 그 URL이 해당 `item_keys`의 `items.permalink` 집합에 포함 | 격리 `reason=link_mismatch` |
| V4(선택) | `permalink`가 비어 있는 항목은 애초에 컴파일 대상에서 제외하고 `compile_status='skipped'` | — |

- `permalink`가 `NULL`/빈 문자열인 항목은 **컴파일하지 않는다.** (출처 없는 문장이 위키에 들어갈 수 없게 만드는 1차 방어)
- 격리 파일: `wiki/_review/{YYYY-MM-DD}.md`에 원문·이유·모델 출력·item_keys를 블록으로 남긴다. 대상 페이지는 **변경하지 않는다.**

### 9.5 패처 규칙

1. **대상 결정**: `WikiEntry.page` → 파일 경로. `allow_new_pages=true`이고 파일이 없으면 `_templates/page.md`로 생성(`action=create_page`).
2. **마커 검사**: 대상 섹션의 `hub:auto:begin section=…`/`hub:auto:end`가 정확히 1쌍인지 확인. 0개거나 2개 이상이면 **그 페이지 전체를 건너뛰고** 격리·경고(`reason=marker_malformed`). 임의 위치에 덧붙이지 않는다.
3. **entry_id**: `sha256(page|section|','.join(sorted(item_keys))|headline)[:16]`.
4. **멱등 적용**
   - `wiki_updates`에 같은 `(page_path, section_id, entry_id)`가 있으면 아무것도 하지 않는다.
   - 같은 `item_keys`에 다른 `headline`이면 `action=update_entry`로 **해당 줄만 교체**(줄 앞의 `<!-- hub:entry id=… -->` 주석으로 식별). 주석이 없으면 append.
5. **줄 형식(고정)**
   ```
   - 2026-12-07 · **{headline}** — {summary} ([{label}]({permalink}), …)
   ```
   `label`은 소스명(`Slack`/`ClickUp`/`GitHub`). 링크 중복은 제거, 최대 3개.
6. **정렬**: 같은 섹션 안에서 날짜 내림차순. 새 줄은 해당 위치에 삽입한다(기계 구역 안에서만 재정렬 허용).
7. **쓰기 절차**: `wiki/.hub-history/{UTC timestamp}/{상대경로}`에 원본 복사 → 임시 파일 작성 → `os.replace`로 원자적 교체 → `wiki_updates` 기록. `history_keep` 초과분 삭제.
8. **front matter 갱신**: `updated_at`, `sources`만. 사람이 넣은 다른 키는 보존.
9. **금지**: 마커 밖 텍스트 수정, front matter 외 메타데이터 추가, 파일 삭제, 페이지 자동 이동(rename).

### 9.6 LLM 없이 동작하는 추출형 컴파일러 (`llm.enabled=false`)

LLM 승인이 나기 전에도 가치가 있어야 한다. `extractive.py`는 규칙 기반으로:

- **페이지 배정**: `container_name`·채널명·저장소명·제목 키워드를 프로젝트 사전(`config`의 `[projects]`, 선택)과 매칭. 실패 시 `00_Inbox`.
- **섹션 배정**: 키워드 규칙 — `결정|확정|하기로|로 변경` → `decisions`, `?|질문|확인 필요|미정` → `questions`, `장애|에러|실패|리스크` → `risks`, `TODO|할 일|까지` → `tasks`, 그 외 `status`.
- **headline**: 첫 문장(마침표·개행 기준) 80자 절단. `summary`: 본문 평문 300자 절단(문장 경계).
- **출처**: 항목 퍼머링크 그대로.
- `confidence=0.5`, `needs_review=false`(추출형은 창작이 없으므로). 품질은 LLM보다 낮지만 **환각은 0**이다.
- 요약이 아니라 "원문 발췌"임을 줄 끝에 표시하지 않는다(가독성). 대신 front matter `sources`와 `hub_updates.action`으로 구분 가능하게 한다.

### 9.7 컴파일 배치·비용 통제
- 대상: `v_items_pending_compile` 중 `permalink`가 있는 항목, `updated_at` 오래된 순.
- 실행당 `max_batches_per_run`(기본 20) 배치까지만. 남으면 `run-daily` 출력에 "남은 배치 N"을 표시.
- 첫 실행(백필)은 수천 건이 될 수 있으므로 **`compile.backfill_max_batches`(기본 5)로 낮게 시작**하고, `README`에 "1주에 걸쳐 따라잡기" 절차를 적는다.

---

## 10. 다이제스트 사양

파일: `wiki/05_Daily_Digest/{YYYY-MM-DD}.md` (KST 기준 날짜)

**생성 규칙**
- 다이제스트는 **파생물**이므로 같은 날짜 파일은 매 실행 **전체 재생성**을 허용한다(유일한 전체 덮어쓰기 예외). 단, `<!-- hub:auto:begin digest -->` 블록 안에서만 쓰고, 사람이 파일 하단에 덧붙인 메모는 보존한다.
- 대상 기간: 이전 실행 시각 ~ 지금(`digest_since`), 첫 실행은 전일 00:00 KST 이후.

**고정 섹션**
1. `## 내게 온 것` — `[me].slack_user_id` 멘션, ClickUp 나에게 할당/코멘트, GitHub 내 리뷰 요청
2. `## 내 담당 변경` — `assignee_ids`에 내 ID가 있고 `updated_at`이 기간 내
3. `## 결정·공지` — 기간 내 `04_Decisions`·프로젝트 `decisions` 섹션에 추가된 줄
4. `## 리스크·질문` — `needs_review`·`questions`·`risks` 항목
5. `## 오늘 첫 3개` — (a) 마감 임박/지연 태스크, (b) 나에게 온 미해결 질문, (c) 차단성 이슈 순으로 결정론적 선정. LLM이 켜져 있으면 **순서만** 조정 가능(항목 추가·삭제 금지)

**줄 형식**: `- {HH:MM KST} {요약} — [출처](permalink)` (요약 120자 이내)
**빈 섹션**: `- 없음` 한 줄. 빈 섹션이라고 제목을 삭제하지 않는다(형식 안정성).
**검증**: 다이제스트의 모든 줄도 V3 링크 검사를 통과해야 한다.

---

## 11. CLI 사양

엔트리포인트: `[project.scripts] hub = "hub.cli:main"` → `uv run hub …`

### 11.1 명령 목록

| 명령 | 설명 | 주요 플래그 |
|---|---|---|
| `hub init` | 디렉터리·DB·`.gitignore` 확인·FTS 점검 | `--force-config` |
| `hub sync` | 소스 증분 수집 | `--source all\|clickup\|github\|slack`, `--scope <id>`, `--since <ISO\|Nd>`, `--full`, `--dry-run`, `--limit N`, `--offline` |
| `hub compile` | 위키 반영 | `--since YYYY-MM-DD`, `--only <section>`, `--max-batches N`, `--dry-run`, `--review` (격리만 다시 시도) |
| `hub digest` | 다이제스트 생성 | `--date YYYY-MM-DD`, `--stdout`, `--dry-run` |
| `hub run-daily` | sync → compile → digest → status | `--dry-run`, `--source …` |
| `hub search` | FTS 검색 | `"질의"`, `--source`, `--container`, `--since`, `--limit 20`, `--json` |
| `hub status` | 상태 요약 | `--json`, `--assert-fresh 26h` |
| `hub doctor` | 환경·권한·시크릿·FTS 점검 | `--fix-permissions` |
| `hub backup` | `VACUUM INTO` 백업 | `--out PATH` |
| `hub purge` | 보존 기간 초과 항목 삭제 | `--older-than 365d`, `--source`, `--dry-run`, `--yes` |
| `hub reindex` | FTS rebuild | — |
| `hub reconcile` | 소스에 없는 항목 표시 | `--source`, `--dry-run` |

### 11.2 `hub sync` 동작
- `--dry-run`: **읽기는 수행**하고, DB에는 아무것도 쓰지 않는다(커서 포함). 출력:
  ```
  [clickup] scope=list:456 (결제 스프린트) window=2026-12-06T22:20Z..2026-12-07T00:30Z
    fetched 42  new 3  changed 5  unchanged 34  would_upsert 8
  [slack]   scope=channel:C0123 (#payments) ... skipped (ENABLE_SLACK=false)
  dry-run: 0 rows written, cursor unchanged
  ```
- `--since 7d`: 백필 기간을 덮어쓴다(워터마크 무시).
- `--full`: `include_private` 여부와 무관하게 지정 기간 전체를 다시 읽고 `content_hash` 변화만 반영.
- `--limit N`: 소스당 최대 레코드 수(테스트·첫 실행 안전장치).
- `--offline`: `tests/fixtures/` 재생. 네트워크 호출 0회(테스트 전용).

### 11.3 `hub compile` 동작
- `--dry-run`: 반영 예정 diff를 `logs/compile-preview-{run_id}.md`로 저장하고 stdout에 요약. `wiki/`·`wiki_updates` 불변.
- 출력 예:
  ```
  batches 3/3  entries 11  appended 7  updated 1  skipped 2 (dup)  quarantined 1
  pages touched: 01_Projects/payments.md, 04_Decisions/2026-12.md, _review/2026-12-07.md
  ```

### 11.4 종료 코드 (launchd·스크립트가 의존)

| 코드 | 의미 |
|---|---|
| 0 | 정상 |
| 1 | 설정·인증·DB 등 치명 오류(사람 개입 필요) |
| 2 | 부분 실패(일부 소스/페이지 실패, 격리 발생) — 다음 실행에서 자동 복구 시도 |
| 3 | `hub doctor`가 심각 문제 발견 |
| 130 | 사용자 중단(Ctrl-C) |

### 11.5 `hub status` 출력(사람용)
```
소스        스코프   마지막 성공            상태     다음 예정
clickup     6       2026-12-07 09:31 KST   ok       오늘 19:30
github      2       2026-12-07 09:31 KST   ok       오늘 19:30
slack       0       —                      disabled  —
items 12,431 · 미컴파일 128 · 위키 페이지 37 · 격리 3
마지막 백업 2026-12-07 09:31 KST
```

### 11.6 `hub doctor` 점검 항목
FTS5/trigram 사용 가능, DB 무결성(`PRAGMA quick_check`), `.env` 권한 `600`, 시크릿 패턴이 `config.toml`·`wiki/`·`logs/`에 없는지, 저장소가 외부 동기화 폴더 안인지, launchd plist 문법(`plutil -lint`), 토큰 유효성(`auth.test`/`/user` 1회 호출), 디스크 여유 공간.

### 11.7 `hub search` 쿼리 규칙
- **질의 길이 ≥ 3**(공백 제외 글자 수): FTS5 `MATCH`.
  ```sql
  SELECT i.item_key, i.source, i.title, i.permalink,
         snippet(items_fts, 1, '«', '»', '…', 12) AS snip
  FROM items_fts JOIN items i ON i.item_id = items_fts.rowid
  WHERE items_fts MATCH ?1
  ORDER BY bm25(items_fts, 3.0, 1.0)   -- 제목 가중치 3
  LIMIT ?2;
  ```
  질의 문자열은 `"` 이스케이프 후 큰따옴표로 감싼 **구문(phrase)** 으로 전달한다(`'"결제 모듈"'`). 사용자 입력을 FTS5 문법 그대로 넘기지 않는다(연산자 주입·구문 오류 방지).
- **질의 길이 < 3**: `LIKE` 폴백. 한국어 2자 단어는 흔하므로 "예외"가 아니라 정상 경로다.
  ```sql
  SELECT item_key, source, title, permalink
  FROM items
  WHERE body_text LIKE ?1 ESCAPE '\' OR title LIKE ?1 ESCAPE '\'
  ORDER BY COALESCE(updated_at, created_at) DESC
  LIMIT ?2;
  -- ?1 = '%' || escape_like(q) || '%'   (%, _, \ 를 \ 로 이스케이프)
  ```
  - 목표: 10만 건 기준 **300ms 이내**. 초과 시 보조 인덱스 도입을 검토한다(§7.3).
- 두 경로 모두 `--json`이면 동일 스키마(`item_key, source, kind, title, snip, permalink, updated_at`)로 출력한다.
- 검색 결과가 0건이면 제안 문구를 stderr에 1줄 출력한다(예: `2자 질의는 부분일치 검색으로 처리했습니다`).

---

## 12. 자동화 (launchd)

### 12.1 진입 스크립트 `scripts/run_daily.sh`
```bash
#!/bin/bash
set -uo pipefail
ROOT="$HOME/dev/company-wiki-hub"
cd "$ROOT" || exit 1
mkdir -p logs
STAMP=$(date +%Y%m%d-%H%M%S)
/opt/homebrew/bin/uv run --project "$ROOT" hub run-daily >>"logs/daily-$STAMP.log" 2>&1
CODE=$?
# 로그 회전: 14일 초과 삭제
find logs -name 'daily-*.log' -mtime +14 -delete 2>/dev/null
if [ $CODE -ne 0 ]; then
  /usr/bin/osascript -e "display notification \"hub run-daily 종료 코드 $CODE\" with title \"Wiki Hub\""
fi
exit $CODE
```

### 12.2 plist 템플릿 `scripts/com.example.wikihub.daily.plist`
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.example.wikihub.daily</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>/Users/CHANGE_ME/dev/company-wiki-hub/scripts/run_daily.sh</string>
  </array>
  <key>WorkingDirectory</key>
  <string>/Users/CHANGE_ME/dev/company-wiki-hub</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>HUB_LOG_LEVEL</key>
    <string>INFO</string>
  </dict>
  <key>StartCalendarInterval</key>
  <array>
    <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>9</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>19</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>2</integer><key>Hour</key><integer>19</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>3</integer><key>Hour</key><integer>19</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>4</integer><key>Hour</key><integer>19</integer><key>Minute</key><integer>30</integer></dict>
    <dict><key>Weekday</key><integer>5</integer><key>Hour</key><integer>19</integer><key>Minute</key><integer>30</integer></dict>
  </array>
  <key>RunAtLoad</key><false/>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>/Users/CHANGE_ME/dev/company-wiki-hub/logs/launchd.out.log</string>
  <key>StandardErrorPath</key><string>/Users/CHANGE_ME/dev/company-wiki-hub/logs/launchd.err.log</string>
</dict>
</plist>
```

**등록·해제**
```bash
cp scripts/com.example.wikihub.daily.plist ~/Library/LaunchAgents/
# CHANGE_ME를 실제 경로로 치환한 뒤:
plutil -lint ~/Library/LaunchAgents/com.example.wikihub.daily.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.wikihub.daily.plist
launchctl kickstart -k gui/$(id -u)/com.example.wikihub.daily   # 즉시 1회 시험
launchctl bootout  gui/$(id -u)/com.example.wikihub.daily        # 해제
```

**유의사항(README·doctor에 포함)**
- `Weekday`: `0`/`7`=일요일, `1`=월요일 … `5`=금요일.
- 노트북이 덮여 있거나 잠들어 있으면 잡이 늦게 실행될 수 있다. **"돌았다"를 가정하지 말고** `hub status --assert-fresh 26h`로 확인한다(§11.5).
- launchd 잡은 셸 프로파일을 읽지 않는다 → PATH·절대경로를 plist에 명시한다(위 템플릿이 그렇게 되어 있다).
- `uv` 경로는 `which uv` 결과로 바꾼다(Apple Silicon 기본 `/opt/homebrew/bin/uv`, Intel `/usr/local/bin/uv`).
- 토큰은 plist에 넣지 않는다. `.env` 또는 Keychain에서 읽는다.

---

## 13. 관측성·오류 처리

### 13.1 로그
- 파일: `logs/hub-{YYYY-MM-DD}.jsonl` (JSON Lines, 1줄 1이벤트), 14일 보관.
- 공통 필드: `ts`(UTC), `level`, `run_id`, `event`, `source`, `scope`, `duration_ms`, `count`.
- 대표 이벤트: `sync.scope.start`, `sync.scope.end`, `sync.retry`, `sync.error`, `compile.batch.end`, `compile.validate.fail`, `compile.patch.end`, `digest.end`, `run.daily.end`.
- 사람용 요약은 stderr에 20줄 이내로 출력한다(launchd 로그에서 바로 읽히게).

### 13.2 오류 분류
```python
class SourceError(Exception):
    transient: bool        # True=재시도, False=즉시 실패
    status: int | None
```
- `transient=True`: 네트워크, 429, 5xx → 재시도 후 실패 시 `partial`.
- `transient=False`: 401/403(권한), 404(스코프 삭제), 스키마 불일치 → 사람 개입 필요, `exit 1`로 승격.
- 한 소스의 `transient=False` 오류는 전체 `run-daily`를 멈추지 않는다. 단 **모든 소스가 인증 실패**면 `exit 1`.

### 13.3 중복 실행 방지
- `data/.lock`(flock)으로 동시 실행을 막는다. 이미 실행 중이면 `exit 0` + 로그 `run.skipped(locked)`.
- `hub run-daily` 도중 프로세스가 죽으면 락 파일은 OS가 해제한다.

---

## 14. 수용 기준 (Acceptance Criteria)

각 항목은 **테스트 또는 실행 명령으로 판정**한다. 통과 전에는 Phase 완료로 보지 않는다.

| ID | 기준 | 판정 방법 |
|---|---|---|
| AC-1 | 모든 명령이 `--help`로 동작하고 존재하지 않는 명령에 비0 종료 | `uv run hub --help`, 서브커맨드 12개 각각 `--help` |
| AC-2 | `hub init`이 `data/ wiki/ logs/`·DB·테이블 4종+FTS·뷰를 만들고, 재실행 시 변경 없음 | `hub init` 2회, 두 번째 출력 `already initialized` |
| AC-3 | `--dry-run`은 DB를 바꾸지 않는다(행 수·커서 동일) | 실행 전후 `SELECT COUNT(*)`·`sync_cursors` 덤프 비교 |
| AC-4 | **멱등성**: 같은 구간 2회 sync → 신규 0건, 위키 중복 엔트리 0건 | fixture 재생 테스트 `test_idempotent_sync_and_compile` |
| AC-5 | **출처 링크 누락 0건**: 위키의 기계 구역 모든 줄에 유효 링크 1개 이상 | `test_every_entry_has_verified_link` + V3 검증기 |
| AC-6 | 쓰기 API 호출 코드가 존재하지 않는다 | AST 스캔 테스트: `src/`에 `httpx.post/put/patch/delete`, `client.request(` 부재 |
| AC-7 | Slack `429 Retry-After` 준수 | MockTransport로 429(2초) 1회 후 200, 주입 시계로 2초 대기·재시도 검증 |
| AC-8 | 시크릿이 저장소·위키·로그에 없다 | `test_gitignore`, `test_no_secrets_in_outputs`, `.env` 권한 600 검사 |
| AC-9 | 한국어 검색 동작(조사 붙은 형태 포함) | `hub search "결제"`(2자→LIKE 폴백)와 `hub search "토스페이먼츠"`(≥3자→MATCH)가 각각 해당 항목 반환, 10만 건 픽스처에서 300ms 이내 |
| AC-10 | LLM 없이 전체 파이프라인 동작 | `HUB_LLM_PROVIDER=none hub run-daily --offline` → exit 0, 위키 생성 |
| AC-11 | launchd 정의가 문법적으로 유효 | `plutil -lint` + README 절차 재현 |
| AC-12 | 부분 실패 격리 | GitHub 500 주입 시 ClickUp은 커서 전진, GitHub 커서 불변, exit 2 |
| AC-13 | 환각 차단 | 가짜 `item_key`·URL을 담은 모델 출력 stub → 격리, 대상 페이지 불변 |
| AC-14 | 마커 손상 보호 | `hub:auto:begin`이 2개인 페이지에 컴파일 → skip + 경고, 파일 해시 불변 |
| AC-15 | 백업/복구 | `hub backup` 후 새 DB로 열어 `COUNT(*)` 동일 |

---

## 15. 테스트 전략

- **프레임워크**: `pytest`. 네트워크는 `httpx.MockTransport`. `conftest.py`의 autouse fixture가 실제 소켓 연결을 차단한다(`socket.socket.connect` monkeypatch) — 테스트 중 실수로 실 API를 부르면 즉시 실패.
- **픽스처**: 실제 응답을 1회 캡처해 `tests/fixtures/{source}/{endpoint}.json`으로 저장. **토큰·이메일·실명·내부 URL은 스크러빙**(`example.com`, `U000…`) 후 커밋. 픽스처도 S-8 레드액션 검사를 통과해야 한다.
- **시계 주입**: `Clock` 프로토콜(`now()`, `sleep()`). 레이트리밋·재시도 테스트는 가짜 시계로 실제 대기 없이 검증.
- **DB**: `tmp_path`에 새 DB. 트랜잭션 롤백 테스트는 하지 않고 매 테스트 새 파일을 쓴다(단순·결정적).
- **커버리지 목표**: 커넥터 파싱·워터마크 계산·패처 멱등성·검증기 4개 영역은 **분기 커버리지 90% 이상**, 전체 라인 75% 이상(`pytest --cov`).
- **금지**: 테스트에서 실 토큰 사용, `time.sleep`으로 실제 대기, 네트워크 스모크 테스트를 CI 필수 경로에 넣기.

---

## 16. Stage 2 확장 골격 (이번에 구현하지 않음)

- `hub serve` — FastAPI + Jinja, `127.0.0.1:8765` **loopback 바인딩 고정**(0.0.0.0 금지), 외부 노출·터널 금지.
- 화면: ① 오늘 대시보드(`status`+`digest`) ② 검색(FTS) ③ 프로젝트 페이지 뷰(위키 렌더) ④ 인물/팀 맥락 ⑤ 결정 타임라인.
- 읽기 전용: GET 라우트만. 쓰기는 "위키 페이지에 사람 메모 추가" 1개로 제한하고, 그마저도 마커 밖에만 쓴다.
- 데이터는 기존 `data/hub.db`를 그대로 읽는다(별도 저장소·동기화 없음).
- Stage 2 착수 전 결정 필요: 인증(로컬 단일 사용자 가정 시 생략 가능), 위키 렌더러(마크다운 파서), LLM Q&A 허용 여부(§3.5와 동일 기준).

---

## 17. 운영 절차

### 17.1 최초 설치 (1일차)
```bash
uv init --python 3.11 --package company-wiki-hub && cd company-wiki-hub
uv add httpx pydantic pydantic-settings
uv add --dev pytest pytest-cov ruff
cp .env.example .env && chmod 600 .env      # 토큰 입력
uv run hub init
uv run hub doctor
uv run hub sync --source clickup --dry-run  # 읽기만 확인
uv run hub sync --source clickup --since 7d # 소량 백필
uv run hub compile --dry-run
```

### 17.2 백필 순서
1. ClickUp만 7일 → `compile --dry-run` 결과를 눈으로 검토(페이지 배정 품질 확인).
2. GitHub 추가, 동일 절차.
3. Slack은 관리자 승인 후 `ENABLE_SLACK=true`, `backfill_days=3`부터.
4. `compile.backfill_max_batches`를 조금씩 올려 1주에 걸쳐 따라잡는다.

### 17.3 정기 점검 (주 1회, 5분)
- `hub status --assert-fresh 26h` (평일 기준)
- `wiki/_review/` 확인 → 오분류면 `config.toml`의 프로젝트 사전·키워드 규칙 보정
- `hub doctor`
- `hub backup` (자동 백업이 없으므로 수동 1회)

### 17.4 토큰 회전
1. 새 토큰 발급 → `.env` 교체(`chmod 600` 유지)
2. `hub doctor`로 유효성 확인
3. 이전 토큰 폐기
4. `logs/`에서 토큰 문자열 부재 확인(로깅 규칙이 지켜졌는지 검증)

### 17.5 문제 해결 표

| 증상 | 원인 후보 | 조치 |
|---|---|---|
| `401`/`invalid_auth` | 토큰 만료·스코프 부족 | `hub doctor`, 스코프 표(§8.5) 재확인 |
| `403` + `x-ratelimit-remaining: 0` | GitHub 한도 소진 | 다음 시간대로 대기, `hub status`로 마지막 성공 확인 |
| Slack 채널이 0개 | 봇이 채널에 초대되지 않음 | 각 채널에 앱 초대(관리자), `conversations.list` 재확인 |
| 위키가 안 늘어남 | `permalink` 없는 항목 / 전부 중복 / `max_batches` 도달 | `hub status`의 미컴파일 수, `compile --verbose` |
| "database is locked" | 다른 실행과 충돌 | 락(§13.3) 확인, 실행 중복 제거 |
| launchd가 안 돎 | 경로 오타·TCC·`uv` 경로 | `launchctl kickstart`, `launchd.err.log`, §5.2 |
| 한글 검색이 안 됨 | FTS 토크나이저 미지원 | `hub doctor` → `unicode61`로 재생성(`hub reindex` 후 `config` 변경) |

---

## 18. 미확정 사항 (사람이 정해야 함)

구현은 아래를 **가정하지 않고** 기본값(보수적)으로 동작해야 하며, 확정되면 설정만 바꾼다.

1. **Slack 토큰 발급 가능 여부·범위** — 관리자 승인 필요 여부. 미승인 시 `slack.enabled=false`로 두고도 시스템은 완전히 동작해야 한다.
2. **LLM 사용 허용 범위** — (a) 외부 SaaS 개인 키 (b) 사내 게이트웨이 (c) 금지. (c)면 `provider=none`이 영구 기본값.
3. **ClickUp 플랜** — 100/min인지 1,000/min인지에 따라 `min_interval` 조정.
4. **사내 규정상 메시지 보관 기간** — `retention_days` 확정.
5. **Google Workspace 연동 여부** — Stage 2.
6. **위키 언어·표기** — 기본 한국어, 코드/식별자는 원문 유지.

---

## 19. 참고 문서 (구현 시 확인한 1차 자료)

- ClickUp 인증(개인 토큰 `pk_`, `Authorization: {token}`): https://developer.clickup.com/docs/authentication
- ClickUp Get Tasks(`date_updated_gt` 밀리초, `include_closed`, 페이지 100): https://developer.clickup.com/reference/gettasks
- ClickUp 레이트리밋(플랜별 100/1,000/10,000, `X-RateLimit-*`, 429): https://developer.clickup.com/docs/rate-limits
- Slack `conversations.history`(Tier 3, `oldest`/`latest`/`inclusive`, 200 권장, cursor): https://docs.slack.dev/reference/methods/conversations.history
- Slack 레이트리밋(429 + `Retry-After`, 1 req/sec 권장): https://docs.slack.dev/apis/web-api/rate-limits
- GitHub 이슈 목록 `since`(ISO8601, per_page 100): https://docs.github.com/en/rest/issues/issues
- GitHub REST 레이트리밋(5,000/h, secondary, `x-ratelimit-*`): https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api

**로컬 검증 기록 (2026-12-06, SQLite 3.46.1)**
- FTS5 + `tokenize='trigram'` 생성 성공. 한국어 부분일치 확인: 본문 "결제가 완료되었습니다"에 대해 `MATCH '"결제가"'` 1건, `MATCH '"토스페이먼츠"'` 1건, `MATCH '"실패 로그"'` 1건.
- **2자 질의 한계 확인**: `MATCH '"결제"'`·`MATCH '"배포"'` → **0건**. → §7.3·§11.7의 LIKE 폴백이 필수임을 실측으로 확인.
- FTS5 외부 콘텐츠 테이블(`content='items'`, `content_rowid='item_id'`) + `INSERT INTO items_fts(items_fts) VALUES('rebuild')` 정상 동작, `LIKE` 검색과 결과 일치.
