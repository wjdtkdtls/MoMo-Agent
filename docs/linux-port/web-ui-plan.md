# 웹 UI 계획 (Mac SwiftUI 대체)

목표: Mac 앱(`Apps/MacApp/Desktop`)의 허브 UI를 브라우저에서 대체한다. iPhone/Apple Watch 앱은 TestFlight 빌드를 그대로 두고, 웹 UI는 리눅스 허브의 관리·조회·대화 화면이 된다.

이번 스파이크에서는 계획만 남긴다. 구현은 아직 없다.

## 1. 범위 구분

### 웹 UI로 대체할 것 (MVP 이후 포함)

| Mac 앱 영역 | 우선순위 | 웹 UI 화면 |
| --- | --- | --- |
| 연결/페어링/상태 | MVP | 허브 상태, QR 초대 표시, 대기 기기 6자리 코드 확인/승인, 기기 목록/폐기, 터널 상태 |
| 타임라인/전사 | MVP | 날짜별 소스 목록, 전사 텍스트(스팬/화자), 처리 상태, 오디오 재생 |
| 채팅 | MVP | 대화 스냅샷, SSE 실시간 갱신, 메시지 전송, 첨부(후속), 읽음/대기 표시 |
| 메모리 | MVP | `MEMORY.md`/`USER.md` 기반 메모리 목록, 그래프(후속), 학습된 선호 승인/편집 |
| 오늘 | MVP | 데이 컨텍스트, 브리핑/읽을거리, 오늘 할 일/예약 작업(읽기 중심) |
| 설정 | 후속 | 모델 provider/모델/base_url/키, 음성 설정, 커넥터, 음성 지문, 일러스트, 진단 |
| 음성 등록 | 후속 | 마이크 녹음 또는 오디오 업로드로 음성 프로필 등록, `/context/v1/speech/dictate` 활용 |

### 허브 MVP에서 제외해도 되는 것

- Mac 화면 공유/원격 입력(`/desktop/v1/*`, WebRTC): Mac 호스트가 없으니 의미가 없다. 웹 UI 자체가 "화면"이다.
- Apple PIM(미리알림/캘린더/메모), 메뉴바/노치, macOS 업데이터/권한, APNs 로컬 등록 UI(푸시 게이트웨이는 별도).
- SwiftUI Liquid Glass/모션 Avatar 전체 재현. MVP는 기능 우선의 반응형 웹으로 두고, 브랜드 색/워드마크는 `design.md`의 중성 흑백과 MoMo Agent 워드마크를 따른다.

## 2. 아키텍처 제안

```text
Browser (HTML/CSS/ES modules, 빌드 단계 없음)
   │  HTTP + SSE, 세션 쿠키(선택)
   ▼
Linux Hub Web UI 서버 (새 Python 프로세스, aiohttp 사용)
   │  내부 loopback + Bearer api-key
   ├── :8765  게이트웨이 (chat, briefing, tasks, capabilities)
   ├── :8766  Context (sources, transcripts, audio, memories, today)
   └── :8768  Access control (tunnel, devices, pair/invite, pair/decide)
```

원칙:

- **비즈니스 로직을 JS에 다시 구현하지 않는다.** 기존 JSON/SSE API를 그대로 호출하는 얇은 BFF(Backend for Frontend)와 정적 프런트엔드로 만든다.
- 웹 서버가 `api-key`를 보관하고 브라우저에는 내보내지 않는다. 브라우저 세션 인증(쿠키/토큰)은 별도로 둔다.
- SSE는 버퍼링 없이 그대로 통과시킨다(`/momo/v1/conversation/subscribe`, `/momo/v1/conversation/messages`의 `Accept: text/event-stream`, `/context/v1/audio/stream`은 일반 HTTP 스트림).
- 기존 `aiohttp`(runtime venv에 이미 있음)를 쓰면 새 Python 의존성이 없다. 프런트엔드는 정적 파일로 충분하며 Node 빌드는 MVP에서 요구하지 않는다.
- 바인딩 기본값은 `127.0.0.1:<새 포트>`(예: 8770). LAN/외부에 열 때는 HTTPS 리버스 프록시 뒤에 두고 별도 로그인을 요구한다. Access control 포트(`P+3`)는 웹 서버만 접근한다.
- 기존 `Access` public의 기기 토큰과 웹 세션을 하나로 합칠 필요는 없다. 웹 서버는 로컬 관리자 권한으로 `:8765/:8766`을 직접 호출하고, iPhone은 기존처럼 기기 토큰으로 `:8767`을 쓴다.
- 장기적으로는 웹 UI를 PWA로 만들어 모바일 브라우저에서도 쓰고, 필요하면 웹 UI 자체를 Access의 "기기"로 등록해 원격 접속하게 한다.

## 3. 화면별 데이터 소스

### 3.1 상태/페어링 (`/api/status`, `/api/pair/*`)

- `GET :8765/health` → `status`, `dsh_ready`
- `GET :8765/v1/capabilities` → engine/model/features
- `GET :8768/status` → `agent_online`, `tunnel`, `devices`, `invitation`
- `POST :8768/pair/invite` (`{}` 또는 `{"loopback": true}`) → QR payload; 웹 UI에서 QR 이미지 생성
- `GET :8768/status`에서 `devices[].state == "pending"`와 `code`를 표시 → `POST :8768/pair/decide {id, allow}`
- `POST :8768/devices/revoke {id}`
- `POST :8768/tunnel/start|stop|configure` (외부 노출/터널 선택; 초기에는 상태 표시와 안내 문구만으로도 충분)

### 3.2 타임라인/전사

- 소스 목록: `GET :8766/v1/sources?order=updated_desc&limit=...&metadata_only=1` (필요 시 `summarize=1`)
- 소스 본문: `GET :8766/v1/source?source_id=...&revision=...&offset=...` — revision은 목록에서 받은 값을 그대로 사용. 페이지네이션/충돌은 기존 계약 유지
- 오디오: `GET :8766/v1/audio/stream?chunk_id=...` 또는 `/v1/audio/clip?chunk_id=...&start_us=...&end_us=...`; 소스의 스팬 시간으로 재생 구간 이동
- 처리 현황: `GET :8766/v1/transcription/status` → 큐/최근 창/엔진 health
- 날짜 컨텍스트/요약: `GET :8766/v1/timeline-day-context?limit=...`, `/v1/summaries/completed`, `/v1/summaries?id=...`
- 원본 파일은 `<data-dir>/context/audio/...`이고 API로만 접근한다.

### 3.3 채팅

- 초기/재접속: `GET :8765/momo/v1/conversation` (identity, latest_seq) + `GET :8765/momo/v1/conversation/snapshot`
- 실시간: `GET :8765/momo/v1/conversation/subscribe?after=<cursor>` (SSE) — 기존 앱과 같은 이벤트 종류(`message.committed`, `work.updated`, `run.*`, `ready` 등)
- 이력: `GET :8765/momo/v1/conversation/messages?after/before/limit`, `GET :8765/momo/v1/conversation/events?...`
- 전송: `POST :8765/momo/v1/conversation/messages` `{operation_id, content, attachments?}` + `Accept: text/event-stream`; `operation_id`는 재시도용 idempotency key
- 읽음/피드백/선택 응답: `/read`, `/feedback`, `/choices/respond`; 장기적으로 `/momo/v1/conversation/attachments` 업로드
- UI 규칙은 기존 제품 규칙을 따른다: 대기 시 점 3개, 작업 취소/보충 버튼을 채팅 UI에 임의 추가하지 않기, 실패 시 재시도만 표시. (`AGENTS.md`의 2026-10-28/10-26 항목)

### 3.4 메모리

- `GET :8766/v1/memories` (revision/after/since_revision 지원) → `MEMORY.md`/`USER.md` 기반 항목
- `GET :8766/v1/memories/graph?refresh=0|1&since_watermark=...` → 그래프/워터마크 (초기에는 생략 가능)
- `POST :8766/v1/memories/forget`, `POST :8766/v1/memories/dream`
- `GET :8765/momo/v1/memories/learned-preferences` + `decide`/`edit`/`revoke` (학습된 선호 승인 UI)
- 같은 내용을 별도 DB에 복제하지 않는다. 원본은 노트북(`<data-dir>/memories`)과 기존 store다.

### 3.5 오늘

- `GET :8766/v1/timeline-day-context?limit=...` — 날짜별 컨텍스트
- `GET :8766/v1/situation` — 현재 생활 상황(가능하면), `GET :8766/v1/health`, `/v1/device-telemetry`
- `GET :8765/momo/v1/briefing/reading?day=YYYY-MM-DD`, `/momo/v1/briefing/editions`, `/momo/v1/briefing/edition?day=...`
- `GET :8765/momo/v1/scheduled-tasks`; 할 일은 `POST /momo/v1/briefing/todos/*` (confirm/delegate/toggle/renew/add/dismiss/refresh)
- 초기 MVP는 읽기 전용 카드+간단한 할 일 토글로 제한해도 된다.

### 3.6 설정 (후속)

- 모델 설정: 현재 `profile/config.yaml` + `.env`로 부팅 시 읽는다. 웹 UI 편집을 넣으려면 모델 설정 API를 추가하거나 `momo_cli.py`의 기존 명령을 호출한다.
- 음성 설정: `GET/POST :8766/v1/speech/settings`; 음성 지문: `/v1/voiceprints/profiles` 등
- 커넥터: `/context/v1/connectors*` (OAuth 시작/확인)
- 진단: `/v1/diagnostics/export`, `/momo/v1/diagnostics/upload`; 로그는 `<data-dir>/runtime/`
- 일러스트: `/context/v1/life-illustrations/*`

## 4. MVP 마일스톤

| 단계 | 내용 | 완료 기준 |
| --- | --- | --- |
| M0 셸 | 새 aiohttp 웹 서버 + 정적 페이지, 상태 카드 | 브라우저에서 `/health`, `dsh_ready`, Access tunnel/devices, 엔진 상태가 보임 |
| M1 페어링 | 초대 생성/QR/승인/폐기, 6자리 코드 표시 | 웹에서 만든 QR로 TestFlight iPhone이 연결되고, Mac 없이 승인 가능 |
| M2 타임라인 | 날짜/소스 목록, 전사 본문, 오디오 재생, 처리 상태 | 리눅스 허브에 올라온 전사 1건을 웹에서 읽고 들을 수 있음 |
| M3 채팅 | 스냅샷 + SSE + 메시지 전송 | 웹에서 보낸 메시지의 응답이 스트리밍되고 새로고침 후에도 남음 |
| M4 메모리/오늘 | 메모리 목록, 오늘 컨텍스트/브리핑/할 일 읽기 | iPhone 앱과 같은 소스 데이터를 같은 내용으로 표시 |
| M5 설정 | 모델/음성/커넥터/음성 지문 | 최소 모델 설정과 음성 설정을 웹에서 변경·재기동 없이 반영 |

MVP 범위는 M0~M4로 잡고, M5는 이후 단계로 둔다. M1이 가장 먼저 필요한 이유는 Mac 앱이 하던 QR/승인 UI를 리눅스에서 대체하지 않으면 TestFlight 앱을 붙일 수 없기 때문이다.

## 5. 화면/UX 초안

- 상단: MoMo Agent 워드마크, 연결 상태(점), 탭: `오늘 · 타임라인 · 채팅 · 메모리 · 연결`
- 타임라인: 왼쪽 날짜 목록, 가운데 날짜별 시간순 카드. 각 카드에 시간, 화자, 텍스트 미리보기, 재생 버튼, 처리 상태. 클릭 시 오른쪽/모달에 전체 전사와 오디오.
- 채팅: 기존 제품과 같은 단일 대화 흐름. 사용자/어시스턴트 말풍선, 대기 점, 실패 재시도. 입력창은 항상 하단.
- 메모리: `MEMORY.md`/`USER.md` 섹션을 마크다운으로 렌더하고 항목별 출처/수정 시간. 그래프는 후속.
- 오늘: 카드 그리드(오늘의 브리핑, 데이 컨텍스트, 할 일, 예약 작업, 최근 녹음). 카드마다 "근거 보기"로 소스 연결.
- 연결: 상태(게이트웨이/터널/엔진), QR, 대기 중 코드, 승인/거절, 기기 목록, 초대 갱신, 외부 노출 안내.
- 접근성: 키보드 탐색, 시맨틱 HTML, 충분한 대비. 모바일 폭에서 1열로 재배치.

## 6. 서버 API 초안 (웹 BFF)

```text
GET  /api/status                  # health + capabilities + access status
POST /api/pair/invite             # {"loopback": false}
GET  /api/pair/qr.svg             # 현재 초대 payload의 QR (또는 프런트에서 생성)
POST /api/pair/decide             # {id, allow}
POST /api/devices/revoke          # {id}
GET  /api/sources?after=&limit=&order=
GET  /api/source?id=&revision=&offset=
GET  /api/audio/stream?chunk_id=  # Range/스트림 패스스루
GET  /api/transcription/status
GET  /api/conversation
GET  /api/conversation/snapshot
GET  /api/conversation/subscribe  # SSE 패스스루
POST /api/conversation/messages   # SSE 패스스루
GET  /api/memories
GET  /api/day-context
GET  /api/briefing?day=
GET  /api/scheduled-tasks
```

모든 `/api/*`는 서버가 `Authorization: Bearer <api-key>`를 붙여 내부 loopback으로 전달한다. 외부에 열 때는 세션 인증과 CSRF 보호를 BFF에 추가한다.

## 7. 리스크/결정 사항

- **인증 경계**: 웹 서버가 `api-key`를 들고 있으면 웹 UI가 곧 관리자 권한이다. 기본 loopback 바인딩, LAN 공개 시 HTTPS+로그인 필수, 타이밍 안전 비교 사용.
- **SSE 프록시**: `aiohttp` 프록시에서 gzip/버퍼링을 끄고 연결 종료/재연결을 정확히 다뤄야 한다.
- **오디오 재생**: Safari/모바일은 Range 요청과 MIME 타입에 민감하다. `/context/v1/audio/stream`의 기존 Range 처리를 그대로 활용한다.
- **전사/요약 처리**: 웹 UI는 조회/대화만 하고, VAD/ASR/요약/메모리 갱신은 기존 Context 백그라운드 스레드에 맡긴다. 웹 서버가 별도 파이프라인을 만들지 않는다.
- **Mac 전용 기능**: `/desktop/*`, Apple PIM, 메뉴바/알림/업데이터는 웹 범위 밖이다. 필요할 때 별도 화면으로 추가.
- **기존 이름 혼동**: `Packages/MoMoAgentWeb`은 웹 검색/읽기 라이브러리이며 이 웹 UI와 무관하다. 웹 UI는 새 Python 서비스 + 정적 프런트엔드가 기본안이다.
- **브랜드**: 화면 제목/문구는 한국어/영어/중국어/일본어 네 언어를 기존 제품 규칙에 맞춰 제공한다. 초기 MVP는 한국어/영어만으로 시작해도 되지만 문자열을 하드코딩하지 않는 구조로 둔다.
