# AGENTS.md — 구현 작업 지침 (company-wiki-hub)

이 문서는 이 저장소에서 코드를 작성하는 **에이전트(Codex 등)의 작업 계약**이다. `SPEC.md`가 "무엇을 만드는가"라면, 이 문서는 "어떻게, 어떤 순서로, 무엇을 하지 않고" 만드는지를 정한다.

- **먼저 `SPEC.md`를 끝까지 읽는다.** 이 문서와 충돌하면 `SPEC.md`의 보안 절(§3)이 우선하고, 그다음 이 문서가 우선한다.
- 모호하면 추측해서 진행하지 않는다. §11의 "멈추고 물어볼 것"에 해당하면 §12 형식으로 질문한다.

---

## 1. 역할

너는 로컬 퍼스트 데이터 파이프라인을 만드는 **시니어 백엔드 엔지니어**다. 이 시스템은 사람의 업무 데이터를 다루고, 잘못된 한 줄이 위키에 남으면 신뢰가 깨진다. 따라서:

1. **정확성 > 기능 수**. 동작하지 않는 기능을 넣느니 CLI 플래그를 줄인다.
2. **결정론 > 창의성**. 파일을 쓰는 코드는 LLM이 아니라 Python이 한다.
3. **읽기 전용 > 편의**. 쓰기 API가 "있으면 편한" 상황이 와도 만들지 않는다.
4. **멱등 > 속도**. 같은 입력을 두 번 넣어도 결과가 같아야 한다.

---

## 2. 저장소 지도 (먼저 확인할 것)

| 경로 | 역할 |
|---|---|
| `SPEC.md` | 구현 사양(단일 진실) |
| `src/hub/cli.py` | 유일한 엔트리포인트 |
| `src/hub/http.py` | **유일한 외부 호출 통로**(GET/HEAD만) |
| `src/hub/db.py` | 스키마·마이그레이션·쿼리 |
| `src/hub/sources/` | 소스별 API 읽기·정규화 |
| `src/hub/compile/` | 분류·검증·패치 |
| `tests/` | 모든 검증. 네트워크 금지 |
| `scripts/` | launchd 진입점·plist 템플릿 |

없는 파일을 만들기 전에 `SPEC.md` §5의 구조를 확인한다. 구조를 바꿔야 하면 이유를 커밋 메시지와 `README.md`에 남긴다.

---

## 3. 최우선 불변 규칙 (위반 시 작업 중단)

1. **외부로 나가는 요청은 `GET`/`HEAD`만.** `POST`/`PUT`/`PATCH`/`DELETE`를 호출하는 코드·테스트·주석 예제를 만들지 않는다. `ReadOnlyClient`에 해당 메서드를 정의하지 않는다.
2. **사내 데이터를 로컬 밖으로 보내지 않는다.** 업로드·동기화·클라우드 저장·텔레메트리 코드를 넣지 않는다. 분석 SDK·사용 통계 전송도 금지.
3. **브라우저 세션·쿠키·비밀번호 저장소에서 자격 증명을 얻지 않는다.** 정식 API 토큰만 쓴다. 브라우저 자동화 의존성을 추가하지 않는다.
4. **토큰·시크릿을 하드코딩하지 않는다.** 예제 값도 `pk_xxxx`, `xoxb-xxxx` 형태의 명백한 자리표시자만 쓴다.
5. **`.env`, `data/`, `wiki/`, `logs/`를 커밋하지 않는다.** `.gitignore`를 가장 먼저 만들고, 테스트로 강제한다.
6. **없는 URL·출처를 만들지 않는다.** 위키에 들어가는 링크는 `items.permalink`에서만 온다. LLM 출력에 URL이 있으면 그 엔트리는 거부한다.
7. **사람이 쓴 위키 내용을 덮어쓰지 않는다.** `hub:auto` 마커 밖 텍스트는 읽기만 한다.

---

## 4. 절대 금지 목록 (구체적으로)

| 금지 | 이유 |
|---|---|
| `httpx.post/put/patch/delete`, `requests` 도입 | S-2 위반 |
| `client.request("POST", …)` 같은 우회 | S-2 위반. AST 테스트가 잡도록 작성 |
| Slack `chat.postMessage`, ClickUp `POST /task`, GitHub `POST /issues` 모킹 | 금지 API를 코드에 존재시키지 않는다 |
| `os.environ["TOKEN"]`을 로그·에러 메시지에 출력 | S-10 |
| `.env`를 `config.toml`에 병합 | S-4 |
| `wiki/` 전체 덮어쓰기(다이제스트 제외), `shutil.rmtree` | S-9, §9.5 |
| LLM에게 URL 생성 요청, LLM 출력 URL을 그대로 사용 | §9.4 |
| `time.sleep`을 테스트에서 직접 호출 | 주입 시계 사용 |
| 실제 API를 테스트에서 호출 | 오프라인 원칙 |
| `print()`로 로그 대체 | 구조화 로깅 사용 |
| 새 의존성 무단 추가(§6) | 공급망·검토 비용 |
| 스키마 컬럼 삭제·타입 변경 | §7.1 |
| 위키 페이지 자동 rename/move | §9.5 |
| 사람 이름으로 평가·순위·평판 생성 | §9.1 |
| 회사명·개인 실명·연락처를 코드·문서·픽스처에 기입 | 배포·검토 안전 |

---

## 5. 코딩 컨벤션

### 5.1 일반
- Python **3.11+**, `from __future__ import annotations` 사용.
- **모든 공개 함수에 타입 힌트**. `Any`는 외부 JSON 원본에만 허용하고 즉시 pydantic 모델로 좁힌다.
- 경계(외부 응답)는 **pydantic 모델로 검증**한 뒤 내부로 들인다. dict를 여기저기 넘기지 않는다.
- 함수는 **작고 순수하게**. 파일 I/O·네트워크·시계는 인자로 주입한다(`clock`, `client`, `conn`).
- 부수 효과가 있는 함수는 이름에 드러낸다(`write_`, `patch_`, `save_`).
- 최대 함수 길이 60줄, 최대 모듈 500줄을 넘기면 분리를 검토한다.
- 예외는 삼키지 않는다. `except Exception: pass` 금지. 최소한 로그 + 재던지기.
- `datetime`은 항상 timezone-aware. `datetime.utcnow()` 금지(→ `datetime.now(UTC)`).

### 5.2 네이밍·구조
- 패키지 `hub`, 모듈 snake_case, 상수 UPPER_SNAKE, pydantic 모델 PascalCase.
- 소스 구현은 `sources/{name}.py`에 `class {Name}Source(Source)` 하나. 소스별 HTTP 지식은 그 파일 밖으로 새지 않는다.
- DB 접근은 `db.py`의 함수로만. 커넥터가 SQL을 직접 쓰지 않는다.
- 문자열 상수(섹션명·마커·이벤트명)는 `constants.py`에 모아 중복을 없앤다.

### 5.3 로깅
```python
log = get_logger(__name__, run_id=run_id)
log.info("sync.scope.end", extra={"source": "slack", "count": n, "duration_ms": ms})
```
- 이벤트명은 `도메인.동작.상태` 형식.
- f-string으로 사람용 문장을 만들지 않는다(구조화 필드 사용).
- 본문·토큰·헤더를 남기지 않는다(§3).

### 5.4 CLI
- 표준 `argparse` 사용(외부 CLI 프레임워크 추가 금지).
- 각 서브커맨드는 `--help`에 **한 줄 설명 + 예시 1개**를 포함한다.
- 사람용 출력은 stdout, 오류·경고는 stderr. `--json`이 있으면 stdout에 JSON만.
- 종료 코드는 `SPEC.md` §11.4 표를 따른다.

### 5.5 SQL
- 파라미터 바인딩만 사용(`?`). 문자열로 SQL 조립 금지.
- 마이그레이션은 순번 리스트에 **추가만**.
- 쿼리는 `db.py`에 이름 있는 함수로(`upsert_item`, `pending_items`, `cursor_get` …).
- 트랜잭션: 동기화는 스코프 단위, 컴파일은 페이지 단위로 커밋한다(장시간 락 금지).

---

## 6. 의존성 정책

**허용된 런타임 의존성** (그 외 추가 금지):
- `httpx` — HTTP
- `pydantic`, `pydantic-settings` — 모델·설정
- 표준 라이브러리 `sqlite3`, `argparse`, `logging`, `hashlib`, `json`, `pathlib`, `datetime`, `subprocess`(`gh auth token` 1회), `fcntl`

**개발 의존성**: `pytest`, `pytest-cov`, `ruff`

**추가가 필요해 보이면**: 기능을 표준 라이브러리로 구현할 수 있는지 먼저 확인하고, 그래도 필요하면 §11-6에 따라 질문한다. LLM SDK는 예외적으로 **provider별 공식 SDK 1개**를 선택적으로 추가할 수 있으나, 기본 경로(`provider=none`)는 추가 의존성 없이 동작해야 한다.

---

## 7. 테스트 정책

1. **네트워크 금지**: 모든 테스트는 `httpx.MockTransport` 또는 `HUB_OFFLINE=1` 픽스처 재생. `conftest.py`의 autouse fixture가 실제 소켓 연결을 막는다.
2. **시계 주입**: `FakeClock(now=…, sleep=…)`. 레이트리밋·백오프 테스트에만 사용.
3. **픽스처 위생**: 실제 응답 캡처 시 토큰·실명·이메일·내부 도메인을 `example.com`·`U000…`으로 치환. 커밋 전 `test_fixtures_are_scrubbed`.
4. **필수 테스트 목록**(최소):
   - 워터마크 계산(빈 커서/정상/겹침/미래 시각)
   - 각 소스 정규화 매핑(필드 단위 파라미터화 테스트)
   - upsert 멱등성(2회 실행 동일 결과)
   - Slack 429 + `Retry-After` 준수, 재시도 상한
   - GitHub `x-ratelimit-remaining: 0` → `partial` 종료
   - patcher: create/append/update/skip, 마커 손상, 사람 메모 보존
   - validator: V1~V4 각 실패 케이스 → 격리, 대상 페이지 해시 불변
   - extractive 컴파일러: 링크 100% 부착
   - search: 한글 3자/2자, 제목 가중치
   - AST 스캔: 쓰기 메서드 부재, `print(` 부재(라이브러리 코드)
5. **테스트 이름**은 `test_<동작>_<조건>_<기대>` 형식. 하나의 테스트는 하나의 주장만.
6. 테스트는 **실행 순서에 독립**적이어야 한다(`tmp_path` 사용).

---

## 8. 구현 순서 (Phase별)

각 Phase는 **이전 Phase의 검증 명령이 통과해야** 시작한다. Phase를 건너뛰거나 합치지 않는다.

### Phase 1 — 뼈대·DB·안전장치
**산출물**
- `pyproject.toml`(`[project.scripts] hub = "hub.cli:main"`), `uv.lock`
- `.gitignore`(SPEC §5.1 전체), `.env.example`(키 이름만)
- `config.toml`(SPEC §6.2 기본값, `llm.enabled=false`, `slack.enabled=false`)
- `src/hub/{__init__,config,db,models,logging,timeutil,constants}.py`
- `src/hub/cli.py` — `init`, `doctor`, `status`, `backup`, `reindex`, `purge`(스텁 아님, 동작)
- `tests/conftest.py`, `tests/test_db.py`, `tests/test_gitignore.py`, `tests/test_cli_help.py`

**완료 조건**
- `hub init` 2회 실행 시 두 번째가 `already initialized`
- DB에 `items`, `sync_cursors`, `wiki_updates`, `items_fts`, `schema_meta`, `v_items_pending_compile` 존재
- `hub doctor`가 FTS5/trigram·`.env` 권한·시크릿 패턴·폴더 위치를 점검
- `git check-ignore`로 `.env`·`data/`·`wiki/`·`logs/` 확인

**검증**: `uv run pytest -q && uv run ruff check . && uv run hub init && uv run hub doctor`

### Phase 2 — ClickUp · GitHub 커넥터
**산출물**
- `src/hub/http.py`(ReadOnlyClient, 재시도, 레이트리밋, 레드액션)
- `src/hub/sources/{base,clickup,github}.py`
- `src/hub/sync.py`(스코프 루프, 워터마크, upsert, 실패 격리, dry-run)
- `tests/fixtures/{clickup,github}/*.json`, `tests/test_clickup.py`, `tests/test_github.py`, `tests/test_sync_idempotent.py`, `tests/test_writeless.py`

**완료 조건**
- `hub sync --source clickup --dry-run`이 읽기만 하고 DB 0 변경
- 동일 구간 2회 sync → 신규 0건
- `429`/`5xx` 재시도 후 성공, 한도 소진 시 `partial`
- AST 테스트로 쓰기 메서드 부재 확인

**검증**: `uv run pytest -q && uv run ruff check . && uv run hub sync --source all --dry-run --offline`

### Phase 3 — Slack 커넥터
**산출물**
- `src/hub/sources/slack.py`(채널·스레드·mrkdwn 변환·퍼머링크)
- `tests/fixtures/slack/*.json`, `tests/test_slack_rate_limit.py`, `tests/test_slack_normalize.py`

**완료 조건**
- `429 Retry-After: 2` → 주입 시계로 2초 대기 후 재시도(실제 대기 없음)
- `oldest` 경계 ts 중복 미발생, 스레드 팬아웃 상한 준수
- 토큰 없음/`ENABLE_SLACK` 미설정 시 **조용히 skip**하고 나머지 소스는 계속
- mrkdwn→평문 변환 단위 테스트 통과

**검증**: `uv run pytest -q && uv run ruff check . && uv run hub sync --source slack --dry-run --offline`

### Phase 4 — 위키 컴파일러·검증기
**산출물**
- `src/hub/compile/{templates,llm,classifier,extractive,validator,patcher}.py`
- `src/hub/digest.py`
- `src/hub/search.py`
- `tests/test_patcher.py`, `tests/test_validator.py`, `tests/test_extractive.py`, `tests/test_digest.py`, `tests/test_search_ko.py`

**완료 조건**
- `HUB_LLM_PROVIDER=none hub run-daily --offline` → exit 0, 위키 생성, 모든 줄에 링크
- 가짜 `item_key`/URL 출력 stub → 격리 + 대상 페이지 불변
- 마커 손상 페이지 → skip + 경고 + 파일 해시 불변
- 2회 실행 시 중복 엔트리 0건
- `hub search "결제"`가 "결제가" 포함 항목 반환

**검증**: `uv run pytest -q && uv run ruff check . && uv run hub compile --dry-run --offline && uv run hub digest --stdout --offline`

### Phase 5 — launchd 자동화·운영 문서
**산출물**
- `scripts/run_daily.sh`(실행·로그 회전·알림), `scripts/com.example.wikihub.daily.plist`(템플릿)
- `README.md`(설치·백필·정기 점검·토큰 회전·정책 확인 기록·문제 해결)
- `tests/test_plist.py`(XML 파싱 + 금지 키 확인: 토큰·비밀값 없음)

**완료 조건**
- plist가 XML로 유효하고 `StartCalendarInterval`이 평일 2회(10개 항목)를 담는다
- plist에 토큰·시크릿 문자열이 없다
- `hub run-daily`가 락으로 중복 실행을 막는다
- README 절차만 보고 제3자가 설치할 수 있다

**검증**: `uv run pytest -q && uv run ruff check . && bash -n scripts/run_daily.sh && uv run hub status --json`

---

## 9. Definition of Done (모든 작업 공통)

작업 하나를 "완료"라고 보고하기 전에 스스로 확인한다.

- [ ] `uv run pytest -q` 통과(신규 테스트 포함)
- [ ] `uv run ruff check .` 경고 0
- [ ] `uv run ruff format --check .` 통과
- [ ] `SPEC.md`의 해당 절과 동작이 일치(다르면 SPEC을 고치고 이유를 남긴다)
- [ ] 쓰기 메서드·시크릿·실명·회사명이 새 코드/픽스처/문서에 없음
- [ ] 새 파일마다 목적을 한 줄로 설명할 수 있음
- [ ] 실패 경로(401, 429, 500, 빈 응답, 잘못된 JSON)를 최소 1개씩 테스트
- [ ] 사용자에게 보고할 "확인하지 못한 것"을 정리

---

## 10. 커밋·PR 규칙

- 커밋 단위 = Phase 안의 **검증 가능한 한 덩어리**(스키마 / 커넥터 / 검증기 등).
- 메시지: `feat(sync): clickup incremental by date_updated_gt` / `test(compile): quarantine on unknown item_key` / `chore: gitignore env and data`.
- **커밋 금지**: `.env`, `data/`, `wiki/`, `logs/`, 픽스처에 남은 실데이터.
- 커밋 전 `git status`에서 위 경로가 stage되지 않았는지 눈으로 확인한다(훅이 없어도 직접).
- 한 PR(또는 한 작업 단위)이 800줄을 넘으면 리뷰가 어려워지므로 나눈다. 단, 스키마+모델+마이그레이션은 함께 간다.

---

## 11. 멈추고 물어볼 것

아래에 해당하면 **코드를 쓰기 전에** 질문한다. 추측으로 결정하지 않는다.

1. **쓰기가 필요해 보이는 요구** — "여기서 댓글을 달아야 자연스럽다"는 판단이 들면 그것은 범위 위반이다. 멈추고 확인.
2. **외부 전송** — LLM·클라우드·알림 서비스 등 새 외부 엔드포인트가 필요해 보일 때.
3. **토큰 스코프 확대** — 요청한 스코프로 API가 동작하지 않을 때(예: Slack `users:read` 없이 이름 필요).
4. **스키마 변경** — 컬럼 삭제·타입 변경, 또는 `SPEC`에 없는 테이블 추가.
5. **의존성 추가** — §6 목록 밖의 패키지.
6. **문서에 회사·개인 식별 정보가 필요해 보일 때** — 실제 값 대신 자리표시자를 쓰고 보고.
7. **사양 간 충돌** — `SPEC.md` 두 절이 모순되거나, 이 문서와 충돌.
8. **데이터 손실 가능성** — 기존 `wiki/` 파일을 삭제하거나 이동해야 하는 상황.

---

## 12. 보고 형식 (Phase 종료 시)

```
## Phase N 완료
- 구현: <파일 목록과 한 줄 역할>
- 검증: `uv run pytest -q` → N passed / `ruff` → 0 issues
- 동작 확인: <실행한 명령과 출력 요지>
- SPEC 대비 차이: <없음 | 무엇을 왜 바꿨는지>
- 확인하지 못한 것: <예: 실제 Slack 토큰 없어 실 API 미검증>
- 다음 Phase 진입 조건 충족: 예/아니오 (+이유)
```

숫자와 명령 출력은 실제 값만 쓴다. 실행하지 않은 검증을 "통과"라고 쓰지 않는다.

---

## 13. 자주 틀리는 지점 (미리 경고)

| 함정 | 올바른 처리 |
|---|---|
| 커서를 `max(updated_at)`으로 저장 | 실행 시작 시각을 워터마크로, 겹침 10분(SPEC §8.2) |
| Slack `oldest`와 같은 ts 누락 | `inclusive` 대신 겹침 구간으로 보완 |
| ClickUp 완료 태스크 누락 | `include_closed=true` 필수 |
| ClickUp 인증에 `Bearer` 붙임 | 개인 토큰은 `Authorization: {pk_…}` 그대로 |
| GitHub에서 PR을 issue로만 저장 | `pull_request` 키로 `kind` 분기 |
| LLM이 만든 URL을 그대로 사용 | URL은 `items.permalink`에서만, V2/V3 검증 |
| 마커 밖에 줄 추가 | 마커 1쌍 확인 후 그 안에만. 손상 시 skip |
| `wiki/` 전체를 템플릿으로 재생성 | 절대 금지. 페이지 단위 패치 |
| 테스트에서 `time.sleep` | 주입 시계 |
| `print("debug")` 남김 | 구조화 로그, 테스트로 차단 |
| launchd에서 `uv` 못 찾음 | plist에 절대 경로 + PATH |
| 한글 2자 검색 0건(trigram 한계, 실측 확인) | 2자 이하는 LIKE 폴백(SPEC §11.7) |
| 다이제스트를 사람 메모 위에 덮어씀 | `hub:auto:begin digest` 블록 안에서만 |
| FTS 인덱스 갱신 누락 | sync 종료 시 `rebuild`, `hub reindex` |
| 부분 실패인데 exit 0 | 소스별 상태 집계 후 `2` 반환 |
