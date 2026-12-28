# WireGuard VPN 경로: 공인 도메인 + HTTPS 리버스프록시 (Tailscale 미사용)

날짜: 2026-12-28
전제: iPhone/외부 클라이언트는 집 WireGuard VPN(`10.32.0.x` → LAN `10.8.1.0/24`)으로 `10.8.1.69`에 접근한다. 더 이상 Tailscale을 쓰지 않는다. TestFlight 앱은 `network=tailscale`, `network=relay`, 또는 신뢰되는 HTTPS(`network=nil`)만 지원한다.

## 결론

VPN 경로에서는 **A안(공인 도메인 + Let's Encrypt + HTTPS 리버스프록시)**이 가장 현실적이다. B안(relay)은 VPN이 이미 제공하는 인바운드 연결을 다시 우회하는 구조인데다, 리눅스용 relay 호스트 포트가 아직 없고 relay HTTPS 엔드포인트용 도메인/인증서도 추가로 필요하다.

이번 구현에서 A안을 실제로 띄워 로컬 curl 수준으로 검증했다. 현재는 도메인이 아직 없어 테스트용 `momo.test` + 사설 테스트 CA로 검증했고, 실제 도메인이 오면 같은 스크립트에 도메인/인증서(또는 DNS-01 provider)만 바꿔 다시 실행하면 된다.

## 1. A vs B 비교

| 항목 | A. HTTPS 리버스프록시 (채택) | B. MoMo relay 모드 |
| --- | --- | --- |
| 경로 | iPhone VPN → `https://도메인` → `10.8.1.69:443` Caddy → `127.0.0.1:8767` Access | iPhone VPN/인터넷 → `https://relay/...` WSS → hub의 relay 호스트 → Access |
| 허브 인바운드 | 443 하나만 열면 됨 (ufw로 VPN/LAN 제한) | hub는 아웃바운드 WSS만 하면 됨 |
| 필요한 인증서/도메인 | 도메인 1개와 유효한 인증서 | relay URL도 HTTPS + 신뢰 인증서 + (별도 도메인/서버 가능) |
| iPhone 앱 요구 | QR의 `endpoint`가 `https://...`, `network` 없음. 앱에서 "자체 서버" 모드로 스캔 | QR에 `network:"relay"` + `relay_code`; 앱의 "암호화 중계" 모드 |
| 허브 쪽 구현 | Python Access `external` provider + Caddy (구현 완료) | relay 서버 배포 + **리눅스 relay 호스트** 필요 |
| 현재 리눅스 지원 | `https-ingress.sh`로 완료 | `Deploy/relay` 서버는 Docker로 빌드/`/healthz` 확인. `NativeRelayHost`는 Swift라 미이식. Python `relay_access.py`는 상태 보관만, `relay_crypto.py`는 암호만 제공 |
| VPN 경로 적합성 | VPN이 주는 LAN 도달성 + 443을 그대로 이용. 추가 홉 없음 | VPN이 있으면 relay의 NAT 우회 장점이 거의 없음. 홉/구성요소가 늘어남 |
| 리스크 | 도메인/인증서(DNS-01), 라우터 DNS static 필요 | 위 + 리눅스 relay 호스트 구현·검증, relay 서버 운영 |

B의 장점은 "집 허브에 인바운드 포트가 없어도 된다"는 것이다. 하지만 지금은 WireGuard VPN으로 인바운드 443이 가능하므로, P2P성 relay를 굳이 쓰면 디버깅할 구성요소만 늘어난다. 나중에 VPN 없이(또는 CGNAT 뒤에서) 쓰고 싶을 때 B를 추가하는 것이 좋다.

## 2. A안 구조

```text
iPhone (WireGuard 10.32.0.x)
  │  DNS: hEX static  hub.example.com → 10.8.1.69
  │  HTTPS :443 (신뢰 인증서)
  ▼
10.8.1.69:443  Caddy (bind 10.8.1.69, SNI=hub.example.com)
  │  reverse_proxy
  ▼
127.0.0.1:8767  Access public
  ├── 127.0.0.1:8765  gateway API/SSE
  ├── 127.0.0.1:8766  Context
  └── 127.0.0.1:8768  Access control (api-key, 외부 비노출)
127.0.0.1:8769  speech bridge (BuzzASR)
```

- Access(`8767`)는 계속 `127.0.0.1`만 리스닝한다. LAN 노출은 Caddy의 `10.8.1.69:443` 하나뿐이다.
- Caddy는 `auto_https disable_redirects`로 `:80`을 잡지 않는다(기존 nginx `:80` 유지). `admin off`, `persist_config off`.
- SSE를 위해 `reverse_proxy`에 `flush_interval -1`을 둔다.
- ufw는 VPN/LAN에서 443만 허용한다.

## 3. DNS/방화벽/인증서 설계

### 3.1 hEX DNS static (라우터, 사용자가 설정)

MikroTik RouterOS 예시:

```text
/ip dns static add name=hub.example.com address=10.8.1.69 comment="MoMo hub"
```

- VPN 클라이언트가 hEX를 DNS로 쓰면 `hub.example.com → 10.8.1.69`로 풀린다.
- 이 머신의 `/etc/resolv.conf`도 현재 DNS 서버가 `10.8.1.1`이므로, 같은 static 레코드가 있으면 Access 서버의 자체 probe(`https://hub.example.com/pair/identity`)도 정상 해석된다. 별도 DNS가 필요하면 이 머신 `/etc/hosts`에 `10.8.1.69 hub.example.com`을 추가한다.
- 도메인의 실제 공개 DNS에 A 레코드를 만들 필요는 없다. Let's Encrypt는 DNS-01로 발급한다.

### 3.2 ufw

이미 이 머신에 다음 규칙을 추가했다(재현 명령):

```sh
sudo ufw allow from 10.32.0.0/24 to any port 443 proto tcp comment 'MoMo hub HTTPS (WireGuard VPN)'
sudo ufw allow from 10.8.1.0/24 to any port 443 proto tcp comment 'MoMo hub HTTPS (LAN)'
```

- 8765/8766/8767/8768/8769는 외부에 열 필요 없다. Access control(`8768`)와 hub API(`8765`)는 절대 VPN/LAN에 직접 노출하지 않는다.
- `ufw`가 활성이고 `sudo -n`이 가능하면 `https-ingress.sh up`도 같은 규칙을 idempotent하게 추가한다.

### 3.3 왜 DNS-01인가

`hub.example.com`은 라우터 내부 DNS에서만 `10.8.1.69`로 풀리고, 공개 A 레코드/포트 포워딩이 없을 수 있다. Let's Encrypt HTTP-01은 공인 인터넷에서 `:80`에 도달해야 하므로 VPN/LAN 전용 구성에는 맞지 않는다. **DNS-01**은 도메인 DNS의 TXT 레코드만으로 인증서를 발급/갱신하므로 이 구성에 맞는다.

### 3.4 Caddy 설치와 DNS-01 provider

- 우분투 `apt`의 Caddy(2.6.2)에는 DNS provider 모듈이 없다. DNS-01을 자동화하려면 provider 모듈이 포함된 Caddy 빌드가 필요하다.
- 이 머신에는 Caddy v2.11.9(`/usr/local/bin/caddy`)가 설치되어 있고, `install-caddy-dns.sh`로 provider를 추가한 빌드를 받을 수 있다.

```sh
# 예: Cloudflare DNS-01 모듈이 포함된 Caddy를 받아 설치
Scripts/linux-port/install-caddy-dns.sh github.com/caddy-dns/cloudflare

# provider 자격 증명은 Caddy 프로세스 환경에만 둔다 (0600)
umask 077
cat > ~/workspace/momo-data/runtime/linux-port/caddy.env <<'EOF'
CF_API_TOKEN=...
EOF
chmod 600 ~/workspace/momo-data/runtime/linux-port/caddy.env

export MOMO_DOMAIN=hub.example.com
export MOMO_EMAIL=you@example.com
export MOMO_CADDY_DNS='cloudflare {env.CF_API_TOKEN}'
Scripts/linux-port/https-ingress.sh up
```

- `https-ingress.sh`는 `$DATA_DIR/runtime/linux-port/caddy.env`(또는 `MOMO_CADDY_ENV_FILE`)을 읽어 Caddy 환경에 넘긴다. `start-hub.sh`의 Caddy 자동 재기동도 같은 파일을 읽는다.
- provider별 Caddyfile 한 줄 문법 예: `cloudflare {env.CF_API_TOKEN}`, `route53`, `duckdns`, `namecheap` 등. 정확한 인자/모듈 경로는 사용하는 provider의 `caddy-dns/*` 문서를 따른다.
- DNS-01 인증서는 Caddy가 자동 갱신/저장한다. 이 스크립트는 Caddy를 현재 사용자로 실행하므로 인증서 저장소는 기본적으로 사용자 홈의 Caddy 데이터 디렉터리(`~/.local/share/caddy`)에 생긴다. `cap_net_bind_service`로 443 바인딩을 허용한다(설치 스크립트가 `setcap` 수행).

### 3.5 파일 인증서 모드 (DNS-01을 다른 클라이언트로 하는 경우)

이미 certbot/acme.sh/다른 호스트의 Caddy 등으로 DNS-01 인증서를 발급했다면 파일 경로를 넘긴다.

```sh
export MOMO_DOMAIN=hub.example.com
export MOMO_TLS_CERT=/etc/letsencrypt/live/hub.example.com/fullchain.pem
export MOMO_TLS_KEY=/etc/letsencrypt/live/hub.example.com/privkey.pem
Scripts/linux-port/https-ingress.sh up
```

- Caddy를 실행하는 사용자가 두 파일을 읽을 수 있어야 한다(필요하면 사본을 만들어 0600).
- 외부에서 갱신할 때는 갱신 후 `https-ingress.sh up`을 다시 실행해 Caddy를 재기동하면 된다.

### 3.6 로컬 테스트용 자체 서명 (iPhone 공인 신뢰 아님)

```sh
MOMO_DOMAIN=momo.test MOMO_SELF_SIGNED=1 Scripts/linux-port/https-ingress.sh up
```

- `$DATA_DIR/runtime/linux-port/tls/selfsigned-{ca.crt,key,crt,key}`를 생성한다.
- 이 모드는 로컬 curl/계약 검증 전용이다. iPhone의 `URLSession`은 이 CA를 신뢰하지 않으므로 실제 TestFlight 페어링에는 공인 인증서가 필요하다.
- Access 서버의 내부 probe가 이 사설 CA를 신뢰하도록, 이 머신의 신뢰 저장소에 CA를 넣고 Access를 재기동해야 한다.

```sh
sudo cp ~/workspace/momo-data/runtime/linux-port/tls/selfsigned-ca.crt \
  /usr/local/share/ca-certificates/momo-local-test-ca.crt
sudo update-ca-certificates
Scripts/linux-port/stop-hub.sh && Scripts/linux-port/start-hub.sh
```

(이번 검증 환경에는 이미 위 CA가 설치되어 있고 `10.8.1.69 momo.test`가 `/etc/hosts`에 추가되어 있다.)

## 4. 실행/페어링 절차

### 4.1 허브 + HTTPS 인그레스

```sh
Scripts/linux-port/start-hub.sh
# 실제 도메인/인증서가 준비된 뒤:
MOMO_DOMAIN=hub.example.com MOMO_CADDY_DNS='cloudflare {env.CF_API_TOKEN}' \
  Scripts/linux-port/https-ingress.sh up
```

`https-ingress.sh up`가 하는 일:

1. Caddyfile 생성 (`$DATA_DIR/runtime/linux-port/Caddyfile`)과 `caddy validate`
2. Caddy를 `10.8.1.69:443`에 기동, `https://도메인/pair/identity` 프록시 확인
3. ufw 규칙(가능하면) 추가
4. Access control에 `provider=external`, `endpoint=https://도메인` 설정 + `/tunnel/start`
5. Access의 `/status`가 `connected`가 될 때까지 대기 (Access가 스스로 `https://도메인/pair/identity`를 probe)

`https-ingress.sh status`로 Caddy/443 확인, `https-ingress.sh down`으로 Caddy 정지 + Access tunnel stop. `stop-hub.sh`도 `caddy.pid`가 있으면 Caddy를 함께 정지한다. `start-hub.sh`는 Access provider가 `external`+enabled이고 Caddyfile이 있으면 Caddy를 자동 재기동한다.

### 4.2 iPhone 페어링 (TestFlight 앱)

1. iPhone에서 WireGuard VPN을 켠다(클라이언트 `10.32.0.x`).
2. 허브에서 초대/QR 생성:

```sh
Scripts/linux-port/invite.py --qr /tmp/momo-pair.png --wait 300
```

   - 이때 초대 payload는 예를 들어 `{"version":1,"application":"MoMoAgent","invitation_id":"...","endpoint":"https://hub.example.com","instance_id":"...","expires":...}`처럼 **`network`가 없는 형태**여야 한다.
   - 스크립트가 표시한 6자리 코드와 기기 이름을 확인하고 승인한다(`--yes`면 자동 승인).
3. iPhone MoMo Agent TestFlight 앱에서 **Tailscale 로그인 없이** 연결 메뉴의 "자체 서버"(more → 自建服务器)를 선택하고 QR을 스캔한다.
4. 앱이 `https://hub.example.com/pair/requests`로 요청하고, 승인 후 `connection`을 받아 `/v1/capabilities`와 `/context/v1/status`를 검증한다. 이후 채팅/전사/컨텍스트는 Access public(`https://hub.example.com/...`)을 통해 기존과 동일하게 흐른다.

## 5. 이번 로컬 검증 결과

환경: `momo.test`(사설 테스트 CA) → Caddy `10.8.1.69:443` → Access `127.0.0.1:8767`. 실제 도메인/실제 WireGuard 클라이언트/실제 iPhone은 아직 없음.

| 확인 항목 | 결과 |
| --- | --- |
| Caddy 리스닝 | `10.8.1.69:443` (nginx `:80`과 별개). Access는 계속 `127.0.0.1:8767` |
| ufw | `443/tcp ALLOW 10.32.0.0/24`, `443/tcp ALLOW 10.8.1.0/24` |
| Access tunnel | `state=connected`, `mode=external`, `endpoint=https://momo.test` |
| 초대 payload | `endpoint=https://momo.test`, `network`/`relay_code` 없음 |
| QR | `qrencode`로 488×488 PNG 생성 |
| 페어링 요청→승인 | HTTPS `POST /pair/requests` → 6자리 코드 → control `/pair/decide` → `state=approved` |
| 반환 connection | `base_url=https://momo.test`, `data_url=https://momo.test/context`, `network` 없음 |
| `pair_check.py --base https://momo.test --cafile ...` | invite payload → approved → capabilities → `/context/v1/status`(workspace 일치, `source_sync=true`, `memory_writer=SuperAgent`) → snapshot → sources → revoke **PASS** |
| HTTPS snapshot | `GET https://momo.test/momo/v1/conversation/snapshot` HTTP 200 |
| HTTPS SSE | `GET https://momo.test/momo/v1/conversation/subscribe?after=0` HTTP/2 200 `text/event-stream`, `ready`/`work.updated`/`message.created` 수신 |
| HTTPS Context status | `GET https://momo.test/context/v1/status` 200, workspace/source_sync/memory_writer 확인 |
| capabilities 메타 | `momo_connection.direct_endpoints=[{base_url:"https://momo.test", data_url:"https://momo.test/context"}]` |

재현 명령(현재 테스트 환경):

```sh
cd ~/workspace/momo-agent
TLS=~/workspace/momo-data/runtime/linux-port/tls
./Scripts/linux-port/pair_check.py --base https://momo.test --cafile "$TLS/selfsigned-ca.crt"
curl --cacert "$TLS/selfsigned-ca.crt" https://momo.test/pair/identity
./Scripts/linux-port/https-ingress.sh status   # MOMO_DOMAIN=momo.test 필요
```

## 6. B안(relay) 조사 결과

- 서버: `Deploy/relay` (Go 1.24, `github.com/coder/websocket`, Dockerfile/docker-compose/Cloudflare Worker 제공). 이 머신에서 Docker 빌드가 성공했고, 실행 후 `GET /healthz`가 `{"agents":0,"ok":true}`를 반환했다.
- 프로토콜: hub는 `wss://<relay>/agent?th=<sha256(routingToken)>`로 접속해 `register`(tokenHash, name, registrationKey)를 보낸다. iPhone은 `wss://<relay>/c/<routingToken>/__alma_e2e__`로 접속하고, 그 안에서 `relay-e2e/v1` ECDH/AES-GCM 핸드셰이크(`RelayCipher`)와 `hreq`/`wopen`/`wmsg` 등의 프레임으로 HTTP를 멀티플렉싱한다.
- 리눅스 허브 쪽: `Apps/MacApp/Access/relay_access.py`는 방 코드/상태 보관만 하고, 실제 WSS 호스트 루프는 Swift `Packages/MoMoAgentAgentClient/Sources/MoMoAgentClient/NativeRelayHost.swift`(Mac 앱)에 있다. `relay_crypto.py`는 Python으로 암호만 구현되어 있다. 즉 **리눅스에서 relay 모드를 쓰려면 `NativeRelayHost`에 해당하는 Python WSS 호스트를 새로 포팅**해야 한다.
- 인증서/도메인: relay URL도 `https://`여야 하고 iPhone `RelayTransport`가 신뢰하는 TLS여야 한다. 따라서 relay로 가도 A의 도메인/인증서 문제가 사라지지 않는다(relay를 공인 VPS에 두면 그 서버의 공인 도메인/인증서가 필요하고, 집 LAN에 두면 A와 같은 사설 도메인+DNS-01 인증서가 필요하다).
- relay 모드의 장점: VPN이 없거나 hub 인바운드 포트가 없는 환경, 밖에서도 공인 relay 경유 가능. 단 VPN 경로에서는 A보다 구성요소가 많고 아직 미이식 부분이 있다.
- 이번 범위에서는 relay 서버 빌드/헬스 체크까지만 했고, 리눅스 relay 호스트와 iPhone relay 페어링은 미구현/미검증이다.

## 7. 주의사항/남은 일

- 실제 도메인을 받으면: hEX DNS static 추가 → (DNS-01 provider 선택) `install-caddy-dns.sh` → `caddy.env` 작성 → `https-ingress.sh up` → QR 페어링. 현재 `momo.test`/사설 CA/`/etc/hosts`는 로컬 검증용이므로 실제 도메인으로 바꾸면 Access provider와 Caddyfile이 새 값으로 덮인다.
- 실제 WireGuard VPN(10.32.0.x)과 실제 iPhone TestFlight 앱 스캔은 아직 미검증이다. 이 머신에는 현재 VPN 클라이언트가 없고, 테스트는 `--resolve`/`/etc/hosts`로 동일한 TLS/HTTP 경로만 검증했다.
- Caddy의 DNS-01 자동 갱신을 쓰려면 provider 자격 증명이 Caddy 프로세스에 계속 제공되어야 한다(`caddy.env`). 파일 인증서 모드라면 갱신 후 `https-ingress.sh up` 재실행이 필요하다.
- 사설 테스트 CA를 이 머신 신뢰 저장소에 설치했다. 정리하려면 `/usr/local/share/ca-certificates/momo-local-test-ca.crt` 삭제 후 `sudo update-ca-certificates`, `/etc/hosts`의 `momo.test` 줄 제거.
- 443은 ufw로 VPN/LAN에만 열었지만, Caddy는 `10.8.1.69`에 바인딩되어 있어 이 호스트의 다른 인터페이스/IP로는 직접 듣지 않는다.
