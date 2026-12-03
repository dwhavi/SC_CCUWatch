# SC_CCUWatch

Star Citizen **Warbond CCU(워본드 업그레이드)** 자동 감시·알림 및 **GitHub Pages 웹 대시보드** 프로젝트입니다.  
외부 라이브러리 없이 Python 3 표준 라이브러리와 정적 HTML/CSS/JS로 구성되어, **GitHub Actions + GitHub Pages**만으로 별도 서버 없이 무료 운영할 수 있고 리눅스 서버 크론잡으로도 그대로 사용할 수 있습니다.

## 주요 기능
1. **GitHub Pages 웹 대시보드 (`docs/`)**
   - **CCU 조회 대시보드**: 필터 조건 일치 워본드, 스토어 전체 워본드(제외 사유 포함), 목표 함선(`Constellation Mk IV Taurus`) 상태 및 단종 D-day 카운트다운, 최근 알림 이력 표시
   - **내 CCU 체인 관리**: 구매한 CCU 기록, 누적 절감액 및 예상 최종 취득가 자동 계산
   - **필터 & GitHub 설정 콘솔**:
     - 가격 구간·최소 할인액·상시 출발 함선 목록·알림 채널 토글을 웹에서 수정하면 **브라우저에서 즉시 재계산 미리보기**
     - GitHub Fine-grained PAT를 연결하면 웹에서 바로 `settings.json`을 저장소로 커밋하고 GitHub Actions를 즉시 실행 가능 (PAT 없이도 JSON 복사/다운로드 및 GitHub 웹 편집 지원)
2. **GitHub Actions 자동 조회 (`.github/workflows/ccu-watch.yml`)**
   - 30분 간격 스케줄 실행 + 수동 실행 + `settings.json` 변경 시 자동 재실행
   - `docs/data/latest.json`과 `docs/data/state.json`을 자동 갱신해 GitHub Pages에 반영
   - Discord Webhook / Telegram Bot 알림 발송 (웹훅/토큰은 GitHub Secrets에 안전하게 보관)
3. **로컬 CLI & 리눅스 크론잡 겸용**
   - `ccu_watch.py`로 콘솔 리포트 확인, 테스트 알림, 서버 크론잡 실행 지원

---

## GitHub로 배포해서 웹에서 보기 (권장)

### 1. GitHub 저장소 생성 및 푸시
```bash
git init
git add .
git commit -m "feat: initial SC_CCUWatch with GitHub Pages dashboard"
git branch -M main

# GitHub CLI(gh) 사용 시:
gh repo create SC_CCUWatch --public --source=. --remote=origin --push
# (비공개 저장소는 GitHub Pro 이상에서 Pages 지원, 무료 계정은 public 권장)
```
> 참고: `settings.json`과 `docs/data/latest.json`에는 시크릿(웹훅/토큰)이 전혀 포함되지 않으므로 Public 저장소에서도 안전합니다.

### 2. GitHub Pages 켜기
1. GitHub 저장소 → **Settings → Pages**
2. **Build and deployment → Source**: `Deploy from a branch`
3. **Branch**: `main`, 폴더: `/docs` 선택 후 **Save**
4. 1~2분 뒤 `https://<본인아이디>.github.io/SC_CCUWatch/` 에서 대시보드 접속 가능!

### 3. 알림용 Secrets 등록 (Discord / Telegram 사용 시)
1. GitHub 저장소 → **Settings → Secrets and variables → Actions → New repository secret**
   - Discord 사용 시: `SC_DISCORD_WEBHOOK_URL`
   - Telegram 사용 시: `SC_TELEGRAM_BOT_TOKEN`, `SC_TELEGRAM_CHAT_ID`
2. 웹 대시보드 **⚙️ 필터 & GitHub 설정** 탭(또는 `settings.json`)에서 Discord/Telegram 토글을 켜고 저장합니다.

### 4. 웹 대시보드에서 바로 설정 저장하기 (선택)
웹 UI에서 **💾 GitHub에 settings.json 저장** 및 **⚡ Actions 즉시 실행** 버튼을 쓰려면 Fine-grained Personal Access Token을 발급해 입력하면 됩니다:
1. GitHub → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**
2. **Repository access**: `Only select repositories` → `SC_CCUWatch` 선택
3. **Repository permissions**:
   - `Contents`: **Read and write** (settings.json 커밋용)
   - `Actions`: **Read and write** (즉시 재조회 트리거용)
4. 생성된 토큰을 대시보드의 **⚙️ 필터 & GitHub 설정** 탭에 입력합니다 (브라우저 `localStorage`에만 저장되며 외부 서버로 전송되지 않습니다).

---

## 로컬에서 미리보기 & CLI 사용법

```bash
# 1) 최신 RSI 데이터 조회 + 대시보드 JSON 갱신
python3 ccu_watch.py --config settings.json --state docs/data/state.json --export-web docs/data/latest.json

# 2) 로컬 웹 서버로 대시보드 확인 (http://localhost:8000)
python3 -m http.server 8000 -d docs

# 콘솔 상태 확인
python3 ccu_watch.py --all-warbonds

# 알림 전송 시뮬레이션 (state 변경 없음)
python3 ccu_watch.py --dry-run

# 웹훅/텔레그램 연결 테스트 (config.json 또는 .env 설정 필요)
python3 ccu_watch.py --test-notify
```

## 리눅스 서버 크론잡으로 직접 운영하는 경우
1. `config.example.json`을 `config.json`으로 복사해 웹훅/토큰 입력 (또는 `.env` 파일 사용)
2. 실행 권한 부여 후 `deploy/crontab.example` 참고해 등록:
   ```bash
   chmod +x deploy/run_cron.sh ccu_watch.py
   crontab -e
   # 5,35 * * * * /path/to/SC_CCUWatch/deploy/run_cron.sh
   ```
