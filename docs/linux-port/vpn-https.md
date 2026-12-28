# WireGuard VPN 경로: 사설 CA + IP SAN HTTPS (도메인/DNS-01 없음)

날짜: 2026-12-28
전제/제약:
- iPhone/외부 클라이언트는 집 WireGuard VPN(`10.32.0.x` → LAN `10.8.1.0/24`)으로만 `10.8.1.69`에 접근한다.
- **도메인을 쓰지 않는다. RouterOS(hEX) 설정도 건드리지 않는다. 공유기 포트포워딩/외부 인바운드 포트도 없다.**
- Tailscale을 쓰지 않는다. ufw는 `10.32.0.0/24`(VPN)와 `10.8.1.0/24`(LAN)의 443만 허용한다.
- TestFlight 앱은 `network=tailscale`, `network=relay`, 또는 신뢰되는 HTTPS(`network=nil`)만 지원한다.

## 결론

VPN 경로에서 **A안(사설 CA + IP SAN 인증서로 `https://10.8.1.69` HTTPS)**을 채택했다. 도메인·DNS-01·ACME·라우터 DNS 변경·포트포워딩이 모두 필요 없고, iPhone에 한 번 루트 CA 프로파일을 설치하면 된다. B안(relay)은 VPN이 이미 제공하는 인바운드 연결을 다시 우회하며, 리눅스용 relay 호스트가 아직 없어 보류한다.

현재 이 머신에는 사설 CA와 `SAN IP:10.8.1.69` 서버 인증서가 생성되어, Caddy가 `https://10.8.1.69:443`에서 Access `127.0.0.1:8767`로 프록시하고 있다. Access tunnel은 `external`/`https://10.8.1.69`로 `connected` 상태다. 실제 iPhone/WireGuard 클라이언트 검증만 남아 있다.

## 1. A vs B

| 항목 | A. 사설 CA + IP SAN HTTPS (채택) | B. MoMo relay 모드 |
| --- | --- | --- |
| 경로 | iPhone VPN → `https://10.8.1.69:443` Caddy → `127.0.0.1:8767` Access | iPhone VPN → `https://relay/...` WSS → hub의 relay 호스트 → Access |
| 도메인/DNS | **불필요** (IP 직접) | relay URL용 도메인/호스트명 + HTTPS 인증서 필요(같은 사설 CA도 가능) |
| 인증서 | 사설 CA 1개 + `SAN IP:10.8.1.69` 서버 인증서. iPhone에 CA 프로파일 1회 설치 | relay 서버 인증서 + iPhone 신뢰 필요 |
| 허브 인바운드 | 443 하나만 ufw로 VPN/LAN 제한. 공인 인바운드 없음 | hub는 아웃바운드 WSS만 |
| iPhone 앱 | QR `endpoint=https://10.8.1.69`, `network` 없음. 앱에서 "자체 서버" 모드 | QR `network:"relay"` + `relay_code` |
| 허브 구현 | 완료 (`make-private-ca.sh`, `https-ingress.sh`, Caddy) | `Deploy/relay` 서버는 Docker 빌드/`/healthz` 확인. 리눅스 relay 호스트는 Swift `NativeRelayHost`만 있어 미이식 |
| VPN 적합성 | VPN 내부 443 직접 사용. 추가 홉 없음 | VPN이 있으면 NAT 우회 장점이 없고 구성요소만 증가 |

## 2. 구조

```text
iPhone (WireGuard 10.32.0.x)
  │  https://10.8.1.69:443  (사설 CA를 iPhone이 신뢰)
  ▼
10.8.1.69:443  Caddy (bind 10.8.1.69, cert SAN IP:10.8.1.69)
  │  reverse_proxy (flush_interval -1, SSE 대응)
  ▼
127.0.0.1:8767  Access public
  ├── 127.0.0.1:8765  gateway API/SSE
  ├── 127.0.0.1:8766  Context
  └── 127.0.0.1:8768  Access control (api-key, 외부 비노출)
127.0.0.1:8769  speech bridge (BuzzASR)
```

- 443을 여는 것은 Caddy뿐이고, `bind 10.8.1.69`이므로 이 호스트의 `10.8.1.69` 인터페이스에만 바인딩된다.
- Caddy는 `auto_https disable_redirects`로 `:80`을 잡지 않는다. 기존 nginx(`:80`)와 8106 설치 페이지(`http.server`)는 그대로 둔다.
- 공유기(hEX) NAT/포트포워딩에 443을 추가하지 않는다. 외부에서 `https://10.8.1.69`에 직접 닿지 않고, WireGuard VPN 안에서만 닿는다.

## 3. 1) 사설 CA와 서버 인증서

스크립트: `Scripts/linux-port/make-private-ca.sh`

```sh
cd ~/workspace/momo-agent
# 기본값: CA CN=MoMo Hub Root CA(10년), 서버 cert SAN=IP:10.8.1.69(825일), CA를 시스템 trust에 등록
# 기존 설치 페이지(10.8.1.69:8106)의 디렉터리에도 함께 배포하려면:
MOMO_INSTALL_SITE_DIR=/home/wjdtkdtls/workspace/dayhack-clone/install-site \
  Scripts/linux-port/make-private-ca.sh
```

생성/갱신 동작:

- `~/workspace/momo-data/runtime/linux-port/tls/ca.crt`, `ca.key`
  - `CN=MoMo Hub Root CA`, CA:TRUE, keyCertSign/cRLSign, 유효기간 3650일. 기존 CA가 유효하면 재사용한다(iPhone에 다시 설치할 필요 없음).
- 같은 디렉터리의 `server.crt`, `server.key`
  - `CN=10.8.1.69`, `SAN=IP:10.8.1.69`, EKU serverAuth, keyUsage digitalSignature/keyEncipherment, 유효기간 825일.
  - SAN이 다르거나 만료가 가까우면 같은 CA로 재발급한다.
- `momo-hub-ca.mobileconfig`
  - 위 루트 CA를 담은 iOS 구성 프로파일(`com.apple.security.root` 페이로드).
- CA를 `/usr/local/share/ca-certificates/momo-hub-ca.crt`에 복사하고 `update-ca-certificates` 실행.
  - 리눅스 시스템 trust에 등록되므로 **Access의 자체 `https://10.8.1.69/pair/identity` probe**와 이 머신의 `curl`이 별도 `--cacert` 없이 통과한다.
  - Access가 이미 실행 중이면 `stop-hub.sh && start-hub.sh`로 재시작해야 새 CA를 읽는다.
- `MOMO_INSTALL_SITE_DIR`을 지정하면 `momo-hub-ca.crt`와 `momo-hub-ca.mobileconfig`를 그 디렉터리에 0644로 복사한다.

파일 경로:

| 파일 | 경로 |
| --- | --- |
| CA (iPhone 설치용) | `/home/wjdtkdtls/workspace/momo-data/runtime/linux-port/tls/ca.crt` |
| CA 프로파일 | `/home/wjdtkdtls/workspace/momo-data/runtime/linux-port/tls/momo-hub-ca.mobileconfig` |
| CA 개인키 (호스트 보관) | `/home/wjdtkdtls/workspace/momo-data/runtime/linux-port/tls/ca.key` |
| 서버 인증서/키 | `.../tls/server.crt`, `.../tls/server.key` |
| 8106 배포 사본 | `/home/wjdtkdtls/workspace/dayhack-clone/install-site/momo-hub-ca.crt`, `.../momo-hub-ca.mobileconfig` |

## 4. 2) Caddy HTTPS와 Access 연결, ufw

순서 메모: Access는 시작할 때 시스템 trust를 읽으므로, CA를 새로 등록한 뒤에는 허브를 재시작해야 한다. 처음 설치라면 `make-private-ca.sh` → `start-hub.sh` → `https-ingress.sh up`, 이미 허브가 떠 있었다면 `make-private-ca.sh` → `stop-hub.sh && start-hub.sh` → `https-ingress.sh up` 순서다.

```sh
Scripts/linux-port/https-ingress.sh up
```

`https-ingress.sh` 기본 동작(도메인 없음):

1. `make-private-ca.sh`를 호출해 `server.crt`/`server.key`를 준비
2. `$DATA_DIR/runtime/linux-port/Caddyfile` 생성 + `caddy validate`:

```caddyfile
{
	admin off
	auto_https disable_redirects
	persist_config off
}
https://10.8.1.69 {
	bind 10.8.1.69
	tls /home/wjdtkdtls/workspace/momo-data/runtime/linux-port/tls/server.crt \
	    /home/wjdtkdtls/workspace/momo-data/runtime/linux-port/tls/server.key
	reverse_proxy 127.0.0.1:8767 {
		flush_interval -1
	}
}
```

3. Caddy를 백그라운드로 기동하고, `curl --cacert ca.crt https://10.8.1.69/pair/identity` 확인
4. ufw 규칙 추가(가능할 때):

```sh
sudo ufw allow from 10.32.0.0/24 to any port 443 proto tcp comment 'MoMo hub HTTPS (WireGuard VPN)'
sudo ufw allow from 10.8.1.0/24 to any port 443 proto tcp comment 'MoMo hub HTTPS (LAN)'
```

5. Access control에 `provider=external`, `endpoint=https://10.8.1.69`을 설정하고 `/tunnel/start`
6. Access `/status`가 `connected`가 될 때까지 대기

`https-ingress.sh status`로 Caddy PID/443 확인, `down`으로 Caddy 정지 + Access tunnel stop. `start-hub.sh`는 Access provider가 `external`+enabled이고 Caddyfile이 있으면 Caddy를 자동 재기동하고, `stop-hub.sh`는 Caddy도 함께 정지한다.

443 충돌 확인(이 머신):

```text
$ sudo ss -ltnp | grep ':443 '
LISTEN 0 4096 10.8.1.69:443 0.0.0.0:* users:(("caddy",pid=...,fd=3))
$ ss -ltnp | grep -E ':(80|8106|876[5-9]) '
LISTEN 0.0.0.0:80          nginx
LISTEN 0.0.0.0:8106        python3 -m http.server .../install-site
LISTEN 127.0.0.1:8765..8769  MoMo hub/Access/speech
```

- 기존에 443을 쓰던 서비스는 없었다. 80은 nginx, 8106은 설치 페이지, 8765~8769는 모두 loopback이다.
- `ufw`는 현재 `443/tcp ALLOW 10.32.0.0/24`와 `443/tcp ALLOW 10.8.1.0/24` 두 규칙이 있다.
- `10.8.1.69:8106` 설치 페이지 서버는 그대로 두었다.

## 5. 3) iPhone 루트 CA 설치 (10.8.1.69:8106 페이지 링크)

8106 서버 루트 디렉터리에 두 파일이 이미 배포되어 있다.

```text
http://10.8.1.69:8106/momo-hub-ca.mobileconfig   (권장: 프로파일 직접 설치)
http://10.8.1.69:8106/momo-hub-ca.crt            (CA 인증서 직접 설치)
```

페이지에 붙일 HTML 예시(기존 버튼 스타일에 맞춘 예):

```html
<div class="card">
  <b>MoMo Agent 허브 HTTPS 루트 CA</b> (WireGuard VPN 안에서만 접속 가능)<br>
  <a class="btn" href="momo-hub-ca.mobileconfig">프로파일 설치 (.mobileconfig)</a><br>
  <a class="btn alt" href="momo-hub-ca.crt">CA 인증서 (.crt)</a>
  <div class="warn">설치 후 설정 → 일반 → VPN 및 기기 관리에서 프로파일 설치,
  그다음 설정 → 일반 → 정보 → 인증서 신뢰 설정에서 <b>MoMo Hub Root CA</b> 전체 신뢰를 켠다.
  WireGuard VPN을 켠 상태에서 Safari로 열 것.</div>
</div>
```

iPhone 절차:

1. WireGuard VPN을 켠다.
2. Safari에서 `http://10.8.1.69:8106/momo-hub-ca.mobileconfig`를 열어 프로파일을 다운로드/설치한다(.crt로 설치해도 동일하게 CA가 추가된다).
3. 설정 → 일반 → VPN 및 기기 관리(또는 프로파일)에서 **MoMo Hub Root CA** 프로파일을 설치.
4. 설정 → 일반 → 정보 → **인증서 신뢰 설정**에서 **MoMo Hub Root CA**의 전체 신뢰를 ON.
5. 이제 `https://10.8.1.69`가 iOS 시스템 trust를 사용하는 `URLSession`에서 신뢰된다.

주의:

- 현재 8106 서버(`python3 -m http.server`)는 `.mobileconfig`를 `application/octet-stream`으로 내려준다. Safari가 프로파일을 바로 열지 않고 파일로 다운로드하면 파일 앱에서 해당 파일을 탭해 설치하면 된다. `.crt`는 `application/x-x509-ca-cert`로 내려온다.
- 앱의 `network=nil` 경로에는 커스텀 TLS 핀닝이 없고 `URLSession` 기본 신뢰를 쓴다. 따라서 사용자 설치 루트 CA + 전체 신뢰로 통과할 것으로 예상하지만, **실제 iPhone에서는 아직 확인하지 않았다.**
- `ca.key`는 루트 개인키다. 이 키가 유출되면 이 CA를 신뢰하는 기기의 트래픽을 위조할 수 있으니 `0600`으로 보관한다.

## 6. 4) 초대/페어링 (endpoint=https://10.8.1.69)

```sh
Scripts/linux-port/invite.py --qr /tmp/momo-ip-pair.png --wait 300
```

- 실제 만든 페이로드:

```json
{"version":1,"application":"MoMoAgent","invitation_id":"<uuid>","endpoint":"https://10.8.1.69","instance_id":"<uuid>","expires":...}
```

  - `endpoint`는 정확히 `https://10.8.1.69`(path 없음), `network`/`relay_code` 없음.
- iPhone TestFlight 앱: 연결 메뉴 → **자체 서버(自建服务器)** → QR 스캔 → 앱의 6자리 코드 확인 → `invite.py`(또는 이후 웹 UI)에서 승인.
- 앱은 승인 후 `connection`을 받아 `GET /v1/capabilities`와 `GET /context/v1/status`를 검증한다.

로컬 검증:

```sh
Scripts/linux-port/pair_check.py --base https://10.8.1.69
# (또는 명시적으로 CA 지정: --cafile ~/workspace/momo-data/runtime/linux-port/tls/ca.crt)
```

`pair_check.py` 통과 내용: invite payload → `POST /pair/requests`(HTTPS) → 로컬 승인 → approved connection(`base_url=https://10.8.1.69`, `data_url=https://10.8.1.69/context`) → `/v1/capabilities` → `/context/v1/status`(workspace 일치, `source_sync=true`, `memory_writer="SuperAgent"`) → snapshot → sources → revoke.

## 7. 이 머신 검증 결과

| 항목 | 결과 |
| --- | --- |
| CA | `CN=MoMo Hub Root CA`, 3650일, `/usr/local/share/ca-certificates/momo-hub-ca.crt` 등록 |
| 서버 cert | `CN=10.8.1.69`, `SAN=IP:10.8.1.69`, 825일, CA로 verify OK |
| iOS 프로파일 | `PayloadType=com.apple.security.root`, CA DER 포함 확인 |
| Caddy | `10.8.1.69:443` 리스닝, Access `127.0.0.1:8767`로 프록시 |
| 443 충돌 | 없음 (`ss -ltnp`: 443=caddy, 80=nginx, 8106=http.server, 8765~8769=loopback) |
| Access tunnel | `state=connected`, `mode=external`, `endpoint=https://10.8.1.69` |
| 초대 payload | `endpoint=https://10.8.1.69`, `network`/`relay_code` 없음 |
| QR | 488×488 PNG 생성 |
| 시스템 trust curl | `curl https://10.8.1.69/pair/identity` 200 (`--cacert` 없이) |
| `pair_check.py --base https://10.8.1.69` | **PASS** |
| HTTPS snapshot / SSE | snapshot 200, `/momo/v1/conversation/subscribe` HTTP/2 `text/event-stream` 수신 |
| Context status | 200, workspace 일치, `source_sync=true`, `memory_writer=SuperAgent` |
| capabilities | `momo_connection.direct_endpoints=[{"base_url":"https://10.8.1.69","data_url":"https://10.8.1.69/context"}]` |
| ufw | `443/tcp ALLOW 10.32.0.0/24`, `443/tcp ALLOW 10.8.1.0/24` |
| 8106 배포 | `http://10.8.1.69:8106/momo-hub-ca.crt` / `.mobileconfig` 200 |
| 아직 미검증 | 실제 WireGuard 클라이언트(10.32.0.x)에서 443 접근, 실제 iPhone 프로파일 신뢰/페어링 |

## 8. B안(relay) 조사

- `Deploy/relay` Go 서버는 Docker로 빌드 성공, `/healthz`=`{"agents":0,"ok":true}` 확인.
- 프로토콜: hub가 `wss://<relay>/agent?th=<sha256(routingToken)>`로 `register`, iPhone이 `wss://<relay>/c/<routingToken>/__alma_e2e__`로 접속해 `relay-e2e/v1` E2EE 핸드셰이크/HTTP 멀티플렉싱.
- 리눅스 쪽 relay 호스트 루프는 Swift `NativeRelayHost`에만 있고 Python은 상태 보관(`relay_access.py`)과 암호(`relay_crypto.py`)만 있다. relay를 쓰려면 Python WSS 호스트 포팅이 필요하다.
- relay URL도 HTTPS 신뢰 인증서가 필요하므로 A의 사설 CA를 공유할 수는 있지만, VPN 내부 443 직접 경로보다 구성요소가 많은데 도메인도 필요할 수 있어 보류. 나중에 VPN 없이 쓰고 싶을 때 후보.

## 9. 선택지: 나중에 도메인을 쓴다면 (현재는 손대지 않음)

RouterOS(hEX) DNS static과 DNS-01은 지금 필요 없지만, 나중에 도메인을 쓰게 되면:

- hEX Winbox: IP → DNS → Static → + → Name=`<도메인>`, Address=`10.8.1.69`, TTL=`1d`, Comment=`MoMo hub`, Apply.
- RouterOS 터미널 복사용:

```text
/ip dns static remove [find name="<도메인>"]
/ip dns static add name="<도메인>" address=10.8.1.69 ttl=1d comment="MoMo hub"
/ip dns static print where name="<도메인>"
```

- Caddy DNS-01(예: DuckDNS): `install-caddy-dns.sh github.com/caddy-dns/duckdns`, `caddy.env`에 `DUCKDNS_API_TOKEN=...`, `MOMO_DOMAIN=<도메인> MOMO_CADDY_DNS='duckdns {env.DUCKDNS_API_TOKEN}' https-ingress.sh up`.
- 지금의 IP 설정을 그대로 쓰면 RouterOS 변경은 전혀 없다.

## 10. 운영 메모

- 서버 인증서는 825일, CA는 10년. 서버 인증서가 만료되기 전에 `make-private-ca.sh`를 다시 실행하면 **같은 CA로** 서버 인증서만 재발급한다(iPhone 프로파일 재설치 불필요).
- CA를 새로 만들면 iPhone 프로파일을 다시 설치해야 한다.
- 기존 `momo.test` 테스트 상태는 정리했다(`/etc/hosts`의 `momo.test` 제거, 시스템 trust의 이전 테스트 CA 제거). 현재는 `https://10.8.1.69`가 정본이다.
- 설치 페이지 HTML은 사용자가 `index.html`에 붙일 수 있도록 위 스니펫과 파일 경로만 제공했다(기존 페이지 파일은 수정하지 않음).
