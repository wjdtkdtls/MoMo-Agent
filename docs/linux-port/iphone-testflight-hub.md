# iPhone TestFlight 앱이 리눅스 허브에 붙는 최소 경로

기준 소스: `Apps/iPhoneApp/Features/RemoteAgent/PhonePairing.swift`, `PhoneRemoteAgent.swift`, `Packages/MoMoAgentAgentClient/Sources/MoMoAgentClient/PairingClient.swift`, `AgentClient.swift`, `ConnectionRoutes.swift`, `Apps/MacApp/Access/access_server.py`, `pairing_store.py`, `rtc_transport.py`

앱 버전 기준: `Config/App.xcconfig`의 `1.0.9 (193)`. TestFlight에 올라간 빌드가 이 소스와 같은 페어링/검증 코드를 쓴다고 가정한다.

## 1. iPhone 앱이 지원하는 연결 방식 (현재 소스)

`PairingInvitation.parse`와 `PhoneRemoteAgent.transport(for:)`가 받는 `network` 값은 세 가지뿐이다.

| `network` | 엔드포인트 조건 | 전송 계층 | 허브 쪽 요구사항 |
| --- | --- | --- | --- |
| 없음(`nil`) | `https://...` 또는 loopback `http://127.0.0.1:<port>` | 일반 `URLSession` | 공인 신뢰 TLS 인증서가 있는 HTTPS 인그레스 |
| `"tailscale"` | 정확히 `http://100.64.0.0/10:<8767>` (path/query 없음) | 앱 내장 Tailnet(Swift `tsnet`) | 허브가 같은 Tailnet의 `:8767`에서 **평문 HTTP**로 닿아야 함 |
| `"relay"` | `https://...` + 43자 `relay_code` | E2EE WebSocket relay | relay 서버 + 허브 쪽 `NativeRelayHost` 상당 구현 |

현재 `main` 소스에는 **`network: "lan"`이 없다.** `docs/plan/lan-access.md`와 `docs/implementation/lan-access-20261112.md`에는 LAN TLS(자체 서명 + 지문 고정) 설계가 있지만, 이 스냅샷의 `pairing_store.py`/`PairingInvitation`에는 반영되어 있지 않고 iOS도 "미접속"으로 기록되어 있다. 따라서 `https://10.8.1.69:8769` 같은 같은 Wi-Fi 직접 연결은 TestFlight 앱이 받지 않는다. (또한 그 문서의 LAN 포트 `8769`는 이 스냅샷의 음성 브리지 포트 `P+4=8769`와 겹친다.)

## 2. 페어링 절차와 데이터

### 2.1 허브가 초대를 만든다

Mac 앱 대신 Access control API(`http://127.0.0.1:P+3`, Bearer = `api-key`)를 호출한다.

```http
POST /pair/invite
Content-Type: application/json
{"loopback": true}      # 로컬 테스트용. 실제 iPhone은 빈 객체 {} 또는 생략
```

응답의 `invitation.payload`가 QR에 넣을 문자열이다.

```json
{
  "version": 1,
  "application": "MoMoAgent",
  "invitation_id": "<uuid>",
  "endpoint": "http://100.x.y.z:8767",
  "instance_id": "<uuid>",
  "expires": 1798442682.37,
  "network": "tailscale"
}
```

- TTL은 300초. 앱은 `expires`가 현재보다 크고 현재+600초 이하일 때만 받는다.
- `network`는 Access의 터널 provider에 따라 붙는다. embedded Tailscale이면 `"tailscale"`, relay이면 `"relay"`+`relay_code`, 그 외에는 없음.
- 실제 iPhone 초대는 터널이 `connected` 상태여야 한다. `{"loopback": true}`는 Access가 loopback HTTP로 테스트할 때만 쓴다.
- Mac 앱 UI에서는 QR로 렌더링했지만, 리눅스에서는 `qrencode`/웹 UI로 렌더링하면 된다(`Scripts/linux-port/invite.py`).

### 2.2 iPhone이 초대를 읽고 기기 요청을 만든다

1. QR 문자열을 `PairingInvitation.parse(text)`로 디코드. 조건: `version==1`, `application=="MoMoAgent"`, endpoint path 없음, network별 규칙 통과.
2. 앱이 40~160자 랜덤 기기 credential을 만들고, `Authorization: Bearer <credential>`로 요청한다.

```http
POST <endpoint>/pair/requests
Content-Type: application/json
{"invitation_id": "<uuid>", "name": "iPhone 이름"}
```

응답:

```json
{"id": "<request uuid>", "name": "...", "code": "123456", "state": "pending", "expires": 1798442682.37}
```

- 같은 초대에 최대 4개의 pending 요청.
- 6자리 `code`가 Mac(또는 리눅스 관리자)의 승인 화면에 보여야 한다.

### 2.3 로컬 승인이 필요하다

액세스 토큰은 초대/QR에 들어가지 않는다. 승인은 control API로만 한다.

```http
POST /pair/decide
Authorization: Bearer <api-key>
{"id": "<request uuid>", "allow": true}
```

iPhone은 2초 간격으로 `GET <endpoint>/pair/requests/<request uuid>`를 폴링한다. `state`가 `approved`가 되면 응답에 `connection`이 붙는다.

```json
{
  "workspace_id": "<uuid>",
  "assistant_id": "<uuid>",
  "instance_id": "<uuid>",
  "base_url": "http://100.x.y.z:8767",
  "data_url": "http://100.x.y.z:8767/context",
  "event_transport": "sse",
  "network": "tailscale"
}
```

- `network`/`relay_code`는 초대와 같은 값이어야 한다.
- `data_url`은 정확히 `base_url + "/context"`.
- 앱은 `connection.instance_id == invitation.instance_id`, `base_url`, `network`, `relay_code`가 초대와 같은지 확인한다. 다르면 `identityChanged`로 중단한다.
- 승인된 기기는 credential의 SHA-256 해시로 `access/devices.sqlite3`에 저장된다. Mac 재시작에도 유지된다.

### 2.4 앱이 연결을 검증한다

`PhoneRemoteAgent.connect`가 credential을 Keychain에 저장하기 전에 두 엔드포인트를 확인한다.

1. `GET /v1/capabilities`
   - `features.run_submission == true`
   - `features.runs_idempotency.durable == true`
   - (위 응답의 `momo_connection`에 직접 엔드포인트/백업 relay 정보가 있으면 경로 목록에 반영)
2. `GET /context/v1/status` (`data_url` 기준)
   - `workspace_id`가 `connection.workspace_id`와 같음
   - `source_sync == true`
   - `memory_writer == "SuperAgent"`

이 두 조건은 이번 리눅스 허브에서 모두 통과했다. `memory_writer`가 다르거나 `source_sync`가 없으면 앱은 연결을 거부한다.

### 2.5 이후 실제 사용 경로

페어링 후 앱은 주로 다음을 호출한다. Access가 허용하는 경로는 `Access/rtc_transport.py`에 한 곳에 모여 있다.

| 용도 | 엔드포인트(주요) |
| --- | --- |
| 연결 확인/프로브 | `GET /pair/identity` (인증 전, tunnel.enabled 전에도 응답), `GET /v1/capabilities`, `GET /context/v1/status` |
| 페어링 | `POST /pair/requests`, `GET /pair/requests/{id}`, `POST /pair/revoke` |
| 채팅 | `GET /momo/v1/conversation/snapshot`, `GET /momo/v1/conversation/subscribe?after=N` (SSE), `GET /momo/v1/conversation/messages`, `POST /momo/v1/conversation/messages` (`Accept: text/event-stream`면 run 이벤트 SSE), `/read`, `/feedback`, `/choices/respond`, `/attachments` |
| 실행 | `POST /v1/runs`, `GET /v1/runs/{id}`, `GET /v1/runs/{id}/events` (SSE), `POST /v1/runs/{id}/stop` 등 |
| 타임라인/전사 | `GET /context/v1/sources`, `/source`, `/source/delta`, `/summaries`, `/summaries/completed`, `/audio/stream`, `/audio/clip`, `/transcription/status`, `/timeline-day-context` |
| 녹음 업로드/음성 | `POST /context/v1/audio/chunks`, `/audio/chunks/batch`, `/audio/chunks/batch-status`, `/speech/settings`, `/speech/dictate`, `/voiceprints/*` |
| 메모리 | `GET /context/v1/memories`, `/memories/graph`, `POST /context/v1/memories/forget`, `/memories/dream`, `GET/POST /momo/v1/memories/learned-preferences*` |
| 오늘/브리핑 | `GET /momo/v1/briefing/reading`, `/editions`, `/edition`, `/scheduled-tasks`, `/proactive`, `POST /momo/v1/briefing/todos/*`, `/briefing/regenerate` |
| 건강/위치/기기 | `GET/POST /context/v1/health`, `/phone-sources`, `/timeline-day-context`, `/device-telemetry`, `/keyboard-diag` |
| 연결/부가 | `GET/POST /context/v1/connectors*`, `/context/v1/situation`, `/context/v1/life-illustrations/*`, `/momo/v1/model/quota` |
| 데스크톱(선택) | `GET /desktop/v1/status`, `/desktop/v1/frame`, `/desktop/v1/frames`(SSE), `POST /desktop/v1/request|claim|release|heartbeat|input|frame-ack`, `POST /desktop/v2/offer` |

Access는 모든 인증 요청에 기기 토큰을 확인한 뒤 `Authorization: Bearer <api-key>`와 `X-MoMo-Session-Key: momo:<assistant_id>`를 붙여 내부 `:P`(chat) 또는 `:P+1`(context)로 프록시한다. 기기 토큰은 Mac/허브의 `api-key`와 다르다.

## 3. 허브에 필요한 데이터

최소 데이터 디렉터리:

```text
<data-dir>/
  connection.json        # schema_version, application, workspace/assistant/instance id, port, base_url, data_url
  api-key                # 0600, 내부 API/control/Access 공유 키
  profile/config.yaml    # 모델 provider/base_url/default
  profile/.env           # OPENAI_API_KEY 등 모델 자격 증명
  profile/memories -> ../memories (초기화 시 심볼릭 링크)
```

실행 중 생성되는 것:

- `context/context.sqlite`, `context/audio/...` — 소스/스팬/오디오 청크
- `runtime/conversation.sqlite`, `scheduled_tasks.sqlite`, `memory-search.sqlite`, `agent.lock`
- `access/devices.sqlite3` — 페어링 초대/기기 승인 상태 (기기 토큰 해시 포함)
- `access/provider.json` — 터널 provider/endpoint/enabled 저장
- `access/relay-*.json` — relay 방 코드
- `runtime/linux-port/*.log` — 이번 스파이크 스크립트의 로그/PID

iPhone 연결에는 `push-gateway.json`이나 APNs가 없어도 된다. 푸시 알림은 나중에 붙일 수 있다.

## 4. 이 리눅스 머신에서 TestFlight 앱을 붙이는 최소 경로

방향 변경(2026-12-28 추가 지시): **Tailscale을 쓰지 않는다.** iPhone은 집 WireGuard VPN(`10.32.0.x` → LAN `10.8.1.0/24`)으로 `10.8.1.69`에 접근한다. 따라서 현재 주 경로는 **A. 공인 도메인 + 신뢰 HTTPS 리버스프록시(`network` 없음)**다. 상세 설계/스크립트/검증은 [vpn-https.md](vpn-https.md)에 있다.

### 4.1 채택: WireGuard VPN + 공인 도메인 HTTPS (`network` 없음)

1. hEX(`10.8.1.1`)의 DNS static에 `hub.example.com → 10.8.1.69`를 추가한다(예: `/ip dns static add name=hub.example.com address=10.8.1.69`). VPN 클라이언트들이 hEX DNS를 쓰도록 한다. `10.8.1.69`의 DNS 서버도 `10.8.1.1`이므로 Access 서버의 자체 probe도 이 레코드를 해석한다.
2. ufw에서 VPN/LAN의 443을 허용한다(스크립트가 추가함): `10.32.0.0/24`, `10.8.1.0/24`.
3. 공인 도메인의 Let's Encrypt 인증서를 DNS-01로 준비하고, Caddy를 `10.8.1.69:443`에 띄운다.

```sh
Scripts/linux-port/start-hub.sh
# DNS-01 provider 모듈이 포함된 Caddy 설치(예: Cloudflare)
Scripts/linux-port/install-caddy-dns.sh github.com/caddy-dns/cloudflare
# credential은 0600 파일에 두고 https-ingress.sh가 Caddy 환경으로 넘긴다
umask 077; printf 'CF_API_TOKEN=%s\n' '<token>' > ~/workspace/momo-data/runtime/linux-port/caddy.env
MOMO_DOMAIN=hub.example.com MOMO_EMAIL=you@example.com \
  MOMO_CADDY_DNS='cloudflare {env.CF_API_TOKEN}' \
  Scripts/linux-port/https-ingress.sh up
```

   - 스크립트는 Caddyfile 생성(`flush_interval -1`로 SSE 대응) → `caddy validate` → Caddy 기동 → Access control을 `external`/`https://hub.example.com`으로 설정 → Access의 probe가 `connected`가 될 때까지 대기한다.
   - Caddy `:80`은 사용하지 않는다(`auto_https disable_redirects`). 기존 nginx `:80` 유지.
   - 인증서는 DNS-01이므로 공개 A 레코드/포트 포워딩이 필요 없다.
4. `Scripts/linux-port/invite.py --qr /tmp/momo-pair.png --wait 300`으로 QR과 6자리 코드를 만든다. 페이로드의 `endpoint`는 `https://hub.example.com`이고 `network`/`relay_code`가 없다.
5. iPhone에서 WireGuard VPN을 켜고 MoMo Agent TestFlight 앱의 연결 메뉴에서 **"자체 서버"**(more → 自建服务器)를 선택한 뒤 QR을 스캔한다. 앱의 6자리 코드가 스크립트 표시와 같은지 확인하고 승인한다.
6. 앱이 승인 후 `connection`을 받고 `GET /v1/capabilities`와 `GET /context/v1/status`를 검증해 연결된다.

이 머신에서의 로컬 검증 결과(테스트 도메인 `momo.test`, 사설 CA):

- Caddy `10.8.1.69:443` → Access `127.0.0.1:8767` 프록시, Access `external` 상태 `connected`
- 초대 payload `endpoint=https://momo.test`, `network` 없음
- HTTPS로 `pair/requests` → 승인 → approved connection, `pair_check.py --base https://momo.test --cafile ...` PASS
- HTTPS snapshot 200, SSE `text/event-stream` 200, `/context/v1/status` 200
- **실제 도메인/공인 인증서/hEX DNS static/실제 iPhone·WireGuard 클라이언트는 아직 미검증.**

### 4.2 선택지: Tailscale embedded (`network: "tailscale"`, 현재 미사용)

리눅스에 Tailscale을 설치하고 `Scripts/linux-port/expose-tailnet.sh`로 `http://100.x:8767`을 포워딩, Access provider를 `embedded`로 두면 TestFlight 앱의 기본 Tailscale 로그인 경로로도 붙는다. Access embedded 상태에 `http://100.100.100.100:8767`을 report했을 때 초대 payload에 `"network":"tailscale"`이 포함되는 것은 확인했지만, 실제 Tailscale 연결은 미검증이다. 현재 방향에서는 쓰지 않는다.

### 4.3 검토 후 보류: relay

`Deploy/relay`(Go 서버, Docker/Cloudflare Worker 제공)와 hub 쪽 `NativeRelayHost`가 필요하다. `Deploy/relay` 서버는 이 머신 Docker에서 빌드되고 `/healthz`가 정상 응답했지만, 리눅스용 relay 호스트(WSS 루프)가 Swift에만 있어 미이식이다. VPN 경로에서는 A보다 구성요소가 많아 보류한다. 상세 비교는 [vpn-https.md](vpn-https.md) 6절.

### 4.4 LAN(`network: "lan"`)

현재 TestFlight 소스가 지원하지 않는다. 앱에 LAN 지원이 추가되면 그때 `https://<lan-ip>:<port>` + `tls_sha256` 초대와 Access 리스너가 필요하다. 이 스냅샷에는 서버 LAN 코드도 없고 `pairing_store.endpoint()`가 HTTPS 또는 loopback만 받는다.

## 5. 확인된 실제 응답 (이 머신)

- 페어링 초대 payload(loopback): `endpoint=http://127.0.0.1:8767`, `network` 없음
- 승인 후 `connection`: `base_url=http://127.0.0.1:8767`, `data_url=.../context`, `instance_id`는 `connection.json`과 일치
- `GET /v1/capabilities`: `run_submission=true`, `runs_idempotency.durable=true`
- `GET /context/v1/status`: `workspace_id` 일치, `source_sync=true`, `memory_writer="SuperAgent"`
- `POST /momo/v1/conversation/messages` (`Accept: text/event-stream`): `run.accepted` → `message.committed` → `run.completed` (vLLM 실제 응답)
- `GET /momo/v1/conversation/subscribe?after=0`: `text/event-stream`로 `ready`, `work.updated` 등 수신

## 6. 주의사항

- `pairing_store.is_tailnet_endpoint`와 `TailnetEndpoint.port`가 **8767을 하드코딩**한다. 허브 기본 포트는 8765(Access 8767)여야 tailscale 초대가 가능하다.
- Access control 포트(`P+3`)와 api-key는 절대 터널/외부에 노출하지 않는다. 공개는 `:P+2`만.
- 초대 QR은 사실상 페어링 자격 증명이다. 300초 TTL이고 승인 전까지 접근이 제한되지만 공유하지 말 것.
- 앱은 승인 직후뿐 아니라 재연결 시에도 `GET /pair/identity`의 `instance_id`를 확인한다. 데이터 디렉터리의 `instance_id`를 유지해야 기존 기기가 끊기지 않는다.
- 기기 폐기는 `POST /devices/revoke`(control, api-key) 또는 기기 자신의 `POST /pair/revoke`(기기 토큰)다.
