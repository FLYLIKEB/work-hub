# company-wiki-hub

사내 업무 도구(ClickUp · GitHub · Slack)의 변경분을 **읽기 전용 API로 증분 수집**해 로컬 SQLite에 보관하고,
**출처 링크가 붙은 줄만** 마크다운 위키(Obsidian 호환)에 반영하며, 평일 하루 두 번 자동 갱신하는 개인용 허브.

> 사내 데이터는 이 맥북 밖으로 나가지 않는다. `data/`·`wiki/`·`logs/`·`.env`는 git에서 제외된다.

- 사양: [SPEC.md](SPEC.md) · 구현 지침: [AGENTS.md](AGENTS.md)
- 의존성: Python 3.11+, [uv](https://docs.astral.sh/uv/), `httpx`, `pydantic`, `pydantic-settings` (LLM SDK는 선택)

## 1. 설치 (1일차)

```bash
git clone <this repo> ~/dev/company-wiki-hub && cd ~/dev/company-wiki-hub   # Documents/Desktop/Downloads 밖 권장
uv sync
cp .env.example .env && chmod 600 .env      # 토큰 입력 (값은 .env에만)
# config.toml: [me] 내 ID, [github].repos, [projects] 키워드 사전 수정
uv run hub init
uv run hub doctor
uv run hub sync --source clickup --dry-run  # 읽기만 확인 (DB 0 변경)
uv run hub sync --source clickup --since 7d # 소량 백필
uv run hub compile --dry-run                # logs/compile-preview-*.md 검토
uv run hub compile && uv run hub digest
```

`wiki/` 폴더를 Obsidian vault로 열면 검색·백링크가 바로 동작한다. Claude Code/Codex에는 `wiki/`만 읽힌다.

### 토큰

| 변수 | 비고 |
|---|---|
| `CLICKUP_API_TOKEN` | `pk_…` 개인 토큰. 헤더에 Bearer 없이 그대로 |
| `GITHUB_TOKEN` | fine-grained PAT(Contents/Issues/Pull requests/Metadata: **Read**). 없으면 `gh auth token` 사용 |
| `SLACK_TOKEN` | 관리자 승인 후에만. 읽기 스코프만: `channels:read channels:history groups:read groups:history users:read team:read` |
| `ENABLE_SLACK=true` | Slack 켜기 (기본 꺼짐) |

`HUB_TOKEN_SOURCE=keychain`이면 `security find-generic-password -s hub:<변수명소문자> -w`로 읽는다.

## 2. 백필 순서

1. ClickUp만 7일 → `compile --dry-run`으로 페이지 배정 품질 확인 → `config.toml [projects]` 보정
2. GitHub 추가, 같은 절차
3. Slack은 관리자 승인 후 `ENABLE_SLACK=true`, `[slack] backfill_days = 3`부터
4. 첫 컴파일은 `compile.backfill_max_batches`(기본 5)로 제한된다. 조금씩 올려 1주에 걸쳐 따라잡는다.

## 3. 자동화 (launchd, 평일 09:30 / 19:30)

```bash
./scripts/install_launchd.sh                                   # 템플릿 경로 치환 + plutil -lint + bootstrap
launchctl kickstart -k gui/$(id -u)/com.example.wikihub.daily  # 즉시 1회 시험
launchctl bootout  gui/$(id -u)/com.example.wikihub.daily      # 해제
```

- launchd는 셸 프로파일을 읽지 않는다. `uv` 경로가 다르면 `UV_BIN`을 plist `EnvironmentVariables`에 넣는다.
- 노트북이 잠들어 있으면 늦게 돈다. "돌았다"를 가정하지 말고 `hub status --assert-fresh 26h`로 확인한다.
- 토큰은 plist에 넣지 않는다. 실패(종료 코드 ≠ 0) 시 macOS 알림이 뜬다.

## 4. 명령

| 명령 | 설명 |
|---|---|
| `hub init` / `hub doctor` | 초기화 / 환경·권한·시크릿·FTS·토큰 점검 (fail 시 exit 3) |
| `hub sync [--source] [--dry-run] [--since 7d] [--full] [--limit N]` | 증분 수집 |
| `hub compile [--dry-run] [--review] [--only decisions]` | 위키 반영 (`--review`: 격리 항목 재시도) |
| `hub digest [--stdout] [--date]` | `wiki/05_Daily_Digest/YYYY-MM-DD.md` |
| `hub run-daily` | sync → compile → digest → status (락으로 중복 실행 방지) |
| `hub view [--open]` | 화면 `data/view.html`: 오늘 브리핑 + 전체 글 목록(검색·서비스·주제 필터). 외부 리소스 0, `run-daily`마다 갱신 |
| `hub serve [--open] [--port 8765]` | 화면 서버(127.0.0.1 전용). 사이드바(접기/펴기)의 **지금 업데이트** 버튼으로 `run-daily`를 수동 실행 |
| `hub search "질의"` | 3자 이상 FTS(trigram), 2자 이하 LIKE (한국어 조사 대응) |
| `hub status [--json] [--assert-fresh 26h]` | 소스별 마지막 성공·미컴파일·격리 |
| `hub backup` / `hub purge --older-than 365d --yes` / `hub reindex` / `hub reconcile` | 유지보수 |

종료 코드: `0` 정상 · `1` 치명(사람 개입) · `2` 부분 실패/격리 · `3` doctor 심각 · `130` 중단.

## 5. 정기 점검 (주 1회, 5분)

- `hub status --assert-fresh 26h`
- `wiki/_review/` 확인 → 오분류면 `config.toml [projects]` 보정 후 `hub compile --review`
- `hub doctor` · `hub backup`
- Slack 편집 메시지 보완: `hub sync --source slack --full --since 7d`

## 6. 토큰 회전

1. 새 토큰 발급 → `.env` 교체(`chmod 600` 유지) 2. `hub doctor`로 유효성 확인 3. 이전 토큰 폐기
4. `grep -r "<이전 토큰 앞 8자>" logs/ wiki/`로 부재 확인

## 7. 문제 해결

| 증상 | 조치 |
|---|---|
| `401`/`invalid_auth` | `hub doctor`, 토큰 스코프 확인 |
| GitHub `403` + 한도 소진 | 해당 소스만 `partial`로 끝나고 다음 실행에 재시도. `hub status` 확인 |
| Slack 채널 0개 | 봇/사용자가 채널 멤버인지 확인 |
| 위키가 안 늘어남 | `hub status`의 미컴파일 수, `permalink` 없는 항목은 `skipped` |
| "database is locked" | 다른 실행과 충돌 — `data/.lock` 확인 |
| launchd가 안 돎 | `logs/launchd.err.log`, 저장 위치(TCC), `uv` 경로 |
| 한글 검색이 안 됨 | `hub doctor` → `search_tokenizer = "unicode61"` 후 `hub reindex` |

## 8. 정책 확인 기록 (SPEC S-7)

회사명·실명은 쓰지 않는다.

| 날짜 | 항목 | 결과 |
|---|---|---|
| _(미확인)_ | 타인 메시지 로컬 보관 허용 / 보관 기간 | 확인 전 `retention_days = 90`, `slack.enabled = false` |
| _(미확인)_ | Slack 토큰 발급 범위 | |
| _(미확인)_ | LLM 사용 허용 범위 (외부 SaaS / 사내 게이트웨이 / 금지) | 확인 전 `llm.enabled = false` |

## 9. SPEC 대비 차이 (구현 시 결정)

- `src/hub/redaction.py` 추가: 레드액션을 저장(db)과 로그(logging) 양쪽에서 쓰므로 순환 import를 피하려고 분리.
- `src/hub/compile/pipeline.py` 추가: 분류→검증→패치→격리 오케스트레이션(§4.1 각 컴포넌트는 그대로).
- `src/hub/default_config.toml`: `hub init --force-config`가 쓰는 기본 설정 원본.
- `scripts/install_launchd.sh` 추가: plist 템플릿의 `CHANGE_ME` 치환·등록을 한 번에.
- 페이지 단위 재개 토큰(§8.2 `state.page`)은 두지 않았다: 실패 시 워터마크를 전진시키지 않고 다음 실행에서 구간 전체를 다시 읽는다(SPEC이 허용한 대안, upsert 멱등). Slack 스레드 이월(`threads_pending`)만 state에 저장.
- 다이제스트 기간은 "전일 00:00 KST ~ 지금"으로 고정: 같은 날 파일을 매 실행 전체 재생성하므로 "이전 실행 이후"로 하면 저녁 실행이 아침 항목을 지운다.
- 추출형 컴파일러는 `confidence=0.5`지만 `review_confidence_below`(0.6) 격리는 **LLM 출력에만** 적용한다(그대로 적용하면 추출형 항목이 전부 격리됨).
- Anthropic 어댑터는 `temperature`를 보내지 않는다: 현재 Claude 모델은 sampling 파라미터를 거부(400). 결정성은 고정 프롬프트 + 결과 캐시(`.cache/llm/`)로 확보. 모델 미지정 시 `claude-opus-5-5`.
- GitHub "내 리뷰 요청"은 issues 응답에 없어 다이제스트에서 아직 빠져 있다(멘션·담당만).
- `hub view`/`hub serve`(SPEC 2단계 대시보드를 앞당김): `serve`는 127.0.0.1에만 열리고, Host가 localhost가 아니거나 기동 시 만든 토큰이 없는 실행 요청은 403. 버튼은 `hub run-daily`를 하위 프로세스로 돌리므로 launchd와 같은 락을 공유한다. 브라우저→로컬 서버 요청이라 외부 API는 여전히 GET/HEAD만 쓴다.
- ClickUp 목록 종료 판정은 응답의 `last_page`(실제 API 필드) + 페이지 크기로 한다(SPEC의 `has_more` 대신).

## 운영 배포

`main`에 푸시하면 GitHub Actions가 잠긴 의존성으로 Ruff와 pytest를 실행하고, 검증한 커밋의 Linux 이미지를 GHCR에 올립니다. Lightsail은 이미지 다이제스트와 커밋을 대조한 뒤 컨테이너를 교체합니다. 공개 주소는 [work.zenleaf.cc](https://work.zenleaf.cc)이며 로그인이 필요합니다.

서버의 `/opt/work-hub/state`에는 DB와 위키, 연동 설정이 있습니다. 배포 중에는 작업 잠금을 잡고 DB를 복사합니다. 새 서버의 커밋 헤더, 대시보드, 상태 API 검증에 실패하면 이전 DB와 컨테이너를 복구합니다. 평일 09:30·19:30(한국 시간) 예약은 서버의 `work-hub-daily.timer`가 담당합니다.

운영 수신기 `deploy/origin/receive.sh`는 관리자가 서버의 `/usr/local/sbin/work-hub-release`에 root 소유로 설치합니다. Actions의 전용 SSH 키는 이 명령만 실행하며, 등록된 서버 호스트 키를 검증합니다. 워크플로에는 `WORK_HUB_DEPLOY_KEY` 비밀과 `WORK_HUB_ORIGIN`, `WORK_HUB_SSH_HOST_KEY` 변수를 사용합니다.
