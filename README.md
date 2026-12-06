# work-hub

사내 Slack·ClickUp·GitHub 변경분을 **로컬 SQLite**에 증분 수집하고, Obsidian용 마크다운 위키와 일일 브리핑을 만드는 개인 도구.
사양: [SPEC.md](SPEC.md) · 에이전트 규칙: [AGENTS.md](AGENTS.md)

> 이 저장소에는 코드만 있다. 수집 데이터(`data/`)와 위키(`wiki/`)는 회사 맥북 로컬에만 두며 gitignore 되어 있다.

## 시작하기
```sh
cp .env.example .env && chmod 600 .env   # 토큰 입력 (없는 소스는 자동 skip)
cp config.example.json config.json       # 프로젝트/시스템/사람 키워드 수정
python3 -m hub.selftest                  # 가짜 데이터로 동작 확인
python3 -m hub.run                       # 수집 → wiki/ 생성
python3 -m hub.search 강사런칭             # 로컬 전문검색
./launchd/install.sh                     # 평일 09:30 / 19:30 자동 실행
```
`wiki/` 폴더를 Obsidian vault로 열면 된다. 의존성: Python 3 표준 라이브러리 + (GitHub 수집 시) `gh` CLI 로그인.
