# AI quota-ring

Windows taskbar widget showing the remaining **5-hour / weekly usage limits** of
**Antigravity**, **Claude Code** and **Codex** as small rings, with time until reset.

Antigravity · Claude Code · Codex 의 5시간/주간 사용량 한도를 작업표시줄에 원형 그래프로 보여주는 Windows 위젯입니다.

<p>
  <img src="docs/taskbar.png" alt="taskbar" height="60"><br>
  <img src="docs/panel.png" alt="detail panel" width="420">
</p>

## 기능

- **작업표시줄 바** — 도구별 주간 잔량(원)과 리셋까지 남은 시간
  - Antigravity 는 이중 원: 바깥 = Gemini, 안쪽 = Claude·GPT (숫자·시간은 Gemini 기준)
  - 잔량 50% 이상 초록, 20% 이상 주황, 그 미만 빨강
- **시스템 사용량** — CPU(미니 그래프) · RAM(사용/전체 GB) · GPU(미니 그래프, VRAM) 를 2초마다 표시
  - 외부 프로세스 없이 Win32 API · 성능 카운터로 측정 (사용률 60% 미만 초록, 85% 미만 주황, 그 이상 빨강)
  - **온도** — GPU 는 NVIDIA 드라이버(nvml.dll)로 바로 표시. CPU 는 Windows 가 일반 권한으로 실제 온도를 주지 않아서,
    [HWiNFO](https://www.hwinfo.com/)(설정 → *Shared Memory Support* 켜기) 또는 LibreHardwareMonitor(*Remote Web Server* 켜기)가
    실행 중이면 그 값을 읽어 표시 (70°C 미만 초록, 85°C 미만 주황)
- **5시간 자동 리셋** — Claude Code · Codex 의 5시간 창이 쉬고 있으면 CLI 로 `"."` 를 보내 창을 미리 돌려 둡니다.
  조회한 실제 리셋 시각 + 1분에 보내므로 쓸데없이 보내지 않고, 한도에 걸려도 리셋까지 덜 기다립니다.
  우클릭 → 5시간 자동 리셋 에서 도구별로 끄고 켜기 · 즉시 보내기 · 전송 기록(`~/.ai-token-widget/ping.log`)
  - Claude 는 `claude -p "." --tools "" --no-session-persistence`, Codex 는 `codex exec --ephemeral -s read-only "."`
  - Claude CLI 로그인이 자주 만료되면 `claude setup-token` 으로 받은 토큰을 `CLAUDE_CODE_OAUTH_TOKEN` 환경 변수로 지정
- **배경 투명** — 작업표시줄 색을 투명색으로 지정해 상자 없이 원·글자만 표시 (우클릭 → 보기)
- **전체화면 자동 숨김** — 게임·영상 등 전체화면 앱이 같은 모니터 앞에 있으면 위젯을 숨기고, 나가면 다시 표시 (우클릭 → 보기)
- **뱃지 모드** — 더블클릭(또는 우클릭 → 뱃지로 축소)으로 원 하나로 축소. 도구별 동심원 + 가운데 최솟값, 다시 더블클릭하면 펼침
- **표시 항목 선택** — 우클릭 → 표시 항목 에서 6개 항목을 각각 켜고 끄기. 꺼진 AI 항목은 조회하지 않고, 시스템 항목이 모두 꺼지면 측정도 멈춤
- **상세 패널** — 바 위에 마우스를 0.7초 올리면 표시, 클릭하면 고정
- 알림 영역(트레이) 옆에 자동 배치, 드래그로 이동, 우클릭 메뉴(새로고침·위치 초기화·종료)
- 2분마다 자동 갱신, 실패 시 마지막 값을 경고와 함께 표시
- **일시정지 / 재개** — 위젯 또는 알림 영역 아이콘 우클릭 → 일시정지. AI 자동 조회와 CPU·RAM·GPU 측정, 시간 표시 갱신을 멈춥니다. 이미 진행 중인 요청은 한 번 완료될 수 있습니다. 다시 누르면 즉시 갱신합니다.
- **최소화** — 우클릭 → 최소화 (알림 영역으로). 아이콘을 클릭하면 복원하며, 우클릭으로 정지·재개·종료할 수 있습니다. 최소화만 하면 조회는 계속됩니다. 일시정지와 최소화는 재실행 시 해제됩니다.
- **전용 아이콘** — 실행 파일과 알림 영역에 이중 링 아이콘을 표시하고, 정지 중에는 일시정지 아이콘으로 바뀝니다. 아이콘이 안 보이면 알림 영역의 숨겨진 아이콘(∧)을 확인하세요.

## 데이터 출처

| 도구 | 방식 |
|---|---|
| Claude Code / Desktop | Claude Code 로그인 파일(`CLAUDE_CONFIG_DIR` 지원), 또는 Claude Desktop의 암호화된 OAuth 캐시(`%LOCALAPPDATA%\Claude-Data` 신규 경로 포함)에서 사용량 조회. 요금제는 프로필 API 값. 토큰이 모두 만료되면 Desktop 이 기록한 사용률(`plan-usage-history.json`)을 표시. Desktop 저장소는 읽기 전용 |
| Codex | `~/.codex/auth.json` 토큰으로 사용량 조회, 실패 시 `~/.codex/sessions` 로그의 마지막 값 |
| Antigravity | Antigravity 가 저장한 Google 로그인으로 Cloud Code 쿼터 요약(`retrieveUserQuotaSummary`)을 직접 조회 — Antigravity 가 꺼져 있어도 약 1초. Gemini 주간 / Claude·GPT 5시간·주간을 그대로 표시. 실패 시 실행 중인 언어 서버 → 앱이 저장한 마지막 값 순서로 대체. (예전의 IDE 백그라운드 실행 방식은 제거) |

토큰은 각 도구의 로그인 파일에서 실행 시점에 읽습니다(Claude 토큰 갱신 시에만 원래 파일에 다시 씀). 이 저장소나 위젯 캐시(`~/.ai-token-widget/`)에는 저장하지 않습니다.

## 설치

### EXE 배포본 (Python 설치 불필요)

`AI-quota-ring-Windows-x64.zip`을 원하는 폴더에 압축 해제하고
`AI-quota-ring.exe`를 실행하세요. Windows 10/11 64비트용입니다.
각 AI 도구에는 기존처럼 로그인되어 있어야 합니다.

자동 시작을 등록하려면 압축 해제한 폴더에서 `install.cmd`를 더블클릭하세요.
EXE 실행만으로는 자동 시작이 등록되지 않습니다. 설치 시 EXE를
`%LOCALAPPDATA%\Programs\AI-quota-ring`에 복사하고 현재 사용자의 시작 프로그램에
등록합니다. 이후 원래 압축 해제 폴더를 이동해도 자동 시작 경로는 유지됩니다.
PowerShell에서는 `powershell -ExecutionPolicy Bypass -File install.ps1`로도 설치할 수 있습니다.
자동 시작 해제는 같은 명령에 `-Uninstall`을 붙입니다.

### 소스에서 실행

요구 사항: Windows 10/11, Python 3.10+ (tkinter 포함), 각 도구에 로그인된 상태

소스 실행 전 `python -m pip install -r requirements.txt`로 의존성을 설치하세요.
Claude Desktop만 사용하는 경우에도 한도를 조회할 수 있습니다. 로그인 토큰이 만료된 경우
Desktop 앱을 열어 로그인 상태를 확인한 뒤 위젯을 새로고침하세요.

```powershell
git clone https://github.com/khw1566/AI-quota-ring.git
cd AI-quota-ring
powershell -ExecutionPolicy Bypass -File install.ps1      # 시작 프로그램 등록 + 실행
powershell -ExecutionPolicy Bypass -File install.ps1 -Uninstall   # 제거
```

수동 실행: `pyw widget.py` · 데이터만 확인: `python collector.py`

### 배포본 빌드

64비트 Python과 tkinter, PyInstaller, `requirements.txt`의 의존성이 필요합니다.
`powershell -ExecutionPolicy Bypass -File build.ps1`로 단일 EXE와 ZIP을
`dist/`에 생성합니다. 빌드는 EXE, 설치 스크립트, README, LICENSE, 문서 이미지만
포함하며 사용자 로그인 파일과 캐시는 포함하지 않습니다.

## 주의

- **비공식 도구**입니다. Anthropic, OpenAI, Google 과 관련이 없습니다.
- 사용하는 조회 경로는 공개 API 가 아니라서 언제든 바뀌거나 막힐 수 있습니다.
- Antigravity OAuth 클라이언트 정보는 저장소에 넣지 않고, 실행 시 설치된 Antigravity 앱에서 읽습니다.
- 자동 리셋은 각 도구에 실제 메시지를 보냅니다(한 번에 수천~수만 토큰). 원하지 않으면 메뉴에서 끄세요.

## License

MIT
