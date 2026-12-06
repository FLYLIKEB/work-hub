# SPEC — 사내 업무 허브 (Local-first Wiki + Daily Digest)

## 0. 보안 경계 (위반 시 즉시 중단)
- 원본 데이터(`data/hub.db`)와 위키(`wiki/`)는 **회사 맥북 로컬에만** 둔다. 개인 Notion/Supabase/클라우드/개인 GitHub로 push 금지.
- `wiki/`, `data/`, `.env`는 `.gitignore`에 포함. 이 저장소에 커밋되는 것은 코드뿐.
- 토큰은 `.env`(chmod 600) 또는 macOS Keychain에서만 읽는다. 로그·위키·커밋에 토큰 출력 금지.
- Slack은 **정식 발급 토큰이 있을 때만** 활성화. 브라우저 쿠키/세션 추출 금지.
- LLM 호출은 회사가 허용한 경로만 사용(예: 회사 계정의 `claude -p`). 미허용이면 LLM 단계 없이 원문 링크 목록만 생성.

## 1. 범위
| 단계 | 포함 | 제외 (나중에) |
|---|---|---|
| MVP (Day 2~5) | ClickUp, GitHub, Slack(허용 시), SQLite+FTS5, 마크다운 위키, launchd | Google Workspace, 웹앱, 임베딩/벡터검색 |
| 2단계 | 로컬 Next.js 대시보드(같은 SQLite 읽기) | 사내 공유/멀티유저 |

## 2. 구조
```
work-hub/
  hub/
    common.py        # .env 로딩, SQLite 스키마/upsert/커서, HTTP(429 재시도)
    sync_clickup.py  # 증분 수집
    sync_github.py   # `gh api` 사용
    sync_slack.py    # 토큰 없으면 skip
    compile.py       # DB 변경분 → wiki/*.md append + digest
    run.py           # sync_* → compile (launchd 진입점)
    search.py        # FTS5(trigram) 로컬 검색
    selftest.py      # 가짜 데이터 회귀 테스트
  config.example.json  # 폴더/토픽 키워드, 결정 키워드
  data/hub.db        # gitignore
  wiki/              # gitignore, Obsidian vault
    00_Inbox/ 01_Projects/ 02_Systems/ 03_People_Teams/ 04_Decisions/ 05_Daily_Digest/
  launchd/           # plist + install.sh
```
- Python 3 표준 라이브러리 우선(`sqlite3`, `urllib`, `json`). 외부 의존성 0개 목표.

## 3. 데이터 모델 (SQLite)
```sql
CREATE TABLE items (
  id TEXT PRIMARY KEY,          -- "{source}:{native_id}"
  source TEXT NOT NULL,         -- slack | clickup | github
  kind TEXT NOT NULL,           -- message | thread_reply | task | comment | pr | issue
  parent_id TEXT,               -- 스레드/태스크 부모
  container TEXT,               -- 채널명 / List명 / repo
  author TEXT,
  title TEXT,
  body TEXT,
  url TEXT NOT NULL,            -- 퍼머링크 (필수)
  status TEXT,
  assignee_me INTEGER DEFAULT 0,
  mentions_me INTEGER DEFAULT 0,
  created_at TEXT, updated_at TEXT,
  compiled_at TEXT              -- NULL이면 아직 위키에 반영 안 됨
);
CREATE VIRTUAL TABLE items_fts USING fts5(title, body, content='items', content_rowid='rowid');
CREATE TABLE cursors (source TEXT PRIMARY KEY, last_synced_at TEXT NOT NULL);
```
- upsert 기준: `id`. `updated_at`이 바뀌면 `compiled_at = NULL`로 되돌려 재컴파일 대상이 됨.

## 4. 수집 (증분)
- 공통: `cursors.last_synced_at` 이후 변경분만. 첫 실행은 `BACKFILL_DAYS`(기본 30) 만큼 백필. 성공 시에만 커서 갱신.
- **ClickUp**: `GET /team/{team_id}/task?date_updated_gt=...&include_closed=true&subtasks=true` + 변경된 태스크의 코멘트.
- **GitHub**: `gh api` 로 지정 repo들의 PR/이슈/코멘트 (`since=`).
- **Slack**: `conversations.list`(내가 멤버인 채널) → `conversations.history?oldest=` → 답글 있는 메시지만 `conversations.replies`. Rate limit(429) 시 `Retry-After` 대기.

## 5. 위키 컴파일
- 입력: `compiled_at IS NULL`인 items.
- 분류: `config.json` 키워드 매칭(채널/List/repo명·제목·본문·작성자). 매칭 안 된 항목은 `00_Inbox/`로 → 키워드 튜닝용.
- 현재 버전은 원문 발췌(160자). LLM 요약은 사내 허용 확인 후 추가(규칙으로 안 되는 것만 LLM에).
- 출력 규칙:
  - 문서를 새로 쓰지 않고 **해당 섹션에 append/갱신**만. 각 문서는 `## 타임라인` 섹션에 날짜순 bullet 추가.
  - **모든 요약 문장 끝에 출처 링크 필수**: `- 결제 PG사 토스로 확정 ([slack](https://...))`. 링크 없는 문장은 컴파일러가 버린다(검증 단계).
  - 결정 사항(“~로 하죠”, “확정”, “결정” 등)은 `04_Decisions/YYYY-MM.md`에도 기록.
- `05_Daily_Digest/YYYY-MM-DD.md`: ① 내 담당 변경분 ② 나를 멘션한 미응답 스레드 ③ 새 결정 사항 — 각 최대 3줄.
- 완료 후 해당 items `compiled_at = now`.

## 6. 스케줄
- `launchd` 평일 09:30, 19:30 → `python3 -m hub.run`. 로그는 `data/run.log`.
- 실패한 소스는 건너뛰고 나머지 진행, digest 상단에 “⚠️ slack sync 실패” 표시.

## 7. 완료 기준 (MVP)
- [ ] `python3 -m hub.run` 1회로 ClickUp+GitHub 수집 → `wiki/05_Daily_Digest/오늘.md` 생성
- [ ] 두 번째 실행 시 신규 변경분만 수집(커서 동작 확인)
- [ ] digest/위키의 모든 bullet에 URL 존재 (`grep`으로 검증)
- [ ] `wiki/`를 Obsidian으로 열어 검색·백링크 동작
- [ ] `12-17-강사런칭.md`에 관련 태스크/스레드가 모임

## 8. 미결 사항 (Day 1 CTO 확인 후 확정)
1. Slack 읽기 토큰 발급 가능 여부·범위
2. 사내 데이터의 LLM(Claude/Codex) 투입 허용 범위
3. 회사 맥북 로컬 저장 및 개인 생산성 툴 사용 허용 여부
