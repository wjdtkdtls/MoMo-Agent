# WireGuard VPN 경로: 기존 자체 서명 인증서 재사용 + IP SAN HTTPS

날짜: 2026-12-28
전제/제약:
- iPhone/외부 클라이언트는 집 WireGuard VPN(`10.32.0.x` → LAN `10.8.1.0/24`)으로만 `10.8.1.69`에 접근한다.
- **도메인을 쓰지 않는다. RouterOS(hEX) 설정도 건드리지 않는다. 공유기 포트포워딩/외부 인바운드 포트도 없다.**
- Tailscale을 쓰지 않는다. ufw는 `10.32.0.0/24`(VPN)와 `10.8.1.0/24`(LAN)의 443만 허용한다.
- TestFlight 앱은 `network=tailscale`, `network=relay`, 또는 신뢰되는 HTTPS(`network=nil`)만 지원한다.

## 결론

VPN 경로에서 **A안(기존 자체 서명 인증서를 그대로 사용하는 `https://10.8.1.69` HTTPS)**을 채택했다. 새 CA/프로파일을 만들지 않는다. 아기사진관 1226 HTTPS용으로 이미 iPhone에 설치·신뢰되고 리눅스 trust store에도 등록된 인증서를 Caddy `tls` 지시자에 그대로 연결한다. B안(relay)은 VPN이 이미 제공하는 인바운드 연결을 다시 우회하며, 리눅스용 relay 호스트가 아직 없어 보류한다.

## 사용하는 기존 인증서

| 항목 | 값 |
| --- | --- |
| 인증서 | `/home/wjdtkdtls/.openclaw/workspace/baby-photos/cert.pem` |
| 개인키 | `/home/wjdtkdtls/.openclaw/workspace/baby-photos/key.pem` (0600) |
| Subject/Issuer | `CN=10.8.1.69` / self-signed |
| SAN | `IP Address:10.8.1.69` |
| 기본 제약 | `CA:TRUE` (critical) |
| Serial | `0A2FEBAF276B1C3053F345971F30B6A3654F4CD1` |
| 유효기간 | `2026-02-28 13:46:39 UTC` ~ `2027-02-28 13:46:39 UTC` |
| 키 | RSA 2048 |
| iPhone 신뢰 | 아기사진관 1226 HTTPS용으로 이미 설치·신뢰됨 |
| 리눅스 trust store | `/usr/local/share/ca-certificates/internal-10-8-1-69.crt` → `/etc/ssl/certs/internal-10-8-1-69.pem` |

- 새 CA 생성/배포, 8106 설치 페이지 링크 추가, iPhone 프로파일 설치는 **불필요**하다. (이전에 만든 `momo-hub-ca.*`는 제거했다.)
- 인증서 자체가 self-signed root이자 서버 인증서이므로 iPhone은 이미 신뢰하고 있고, 리눅스 시스템 trust에도 있어 Access의 자체 probe와 `curl`이 별도 `--cacert` 없이 통과한다.
- 선택적 fallback 스크립트 `Scripts/linux-port/make-private-ca.sh`는 남겨 두었지만 현재 구성에서는 호출하지 않는다.

## A vs B

| 항목 | A. 기존 인증서 재사용 HTTPS (채택) | B. MoMo relay 모드 |
| --- | --- | --- |
| 경로 | iPhone VPN → `https://10.8.1.69:443` Caddy → `127.0.0.1:8767` Access | iPhone VPN → `https://relay/...` WSS → hub의 relay 호스트 → Access |
| 도메인/DNS | **불필요** (IP 직접) | relay URL용 도메인/호스트명 + HTTPS 인증서 필요 |
| 인증서 | 이미 iPhone·리눅스가 신뢰하는 기존 cert/key 재사용. 새 CA/프로파일 없음 | relay 서버 인증서 + iPhone 신뢰 필요 |
| 허브 인바운드 | 443 하나만 ufw로 VPN/LAN 제한. 공인 인바운드 없음 | hub는 아웃바운드 WSS만 |
| iPhone 앱 | QR `endpoint=https://10.8.1.69`, `network` 없음. 앱에서 "자체 서버" 모드 | QR `network:"relay"` + `relay_code` |
| 허브 구현 | 완료 (`https-ingress.sh` + Caddy) | `Deploy/relay` 서버는 Docker 빌드/`/healthz` 확인. 리눅스 relay 호스트는 Swift `NativeRelayHost`만 있어 미이식 |
| VPN 적합성 | VPN 내부 443 직접 사용. 추가 홉 없음 | VPN이 있으면 NAT 우회 장점이 없고 구성요소만 증가 |

## 구조

```text
iPhone (WireGuard 10.32.0.x)
  │  https://10.8.1.69:443  (기존 자체 서명 인증서를 이미 신뢰)
  ▼
10.8.1.69:443  Caddy (bind 10.8.1.69, tls baby-photos/cert.pem+key.pem)
  │  reverse_proxy (flush_interval -1, SSE 대응)
  ▼
127.0.0.1:8767  Access public
  ├── 127.0.0.1:8765  gateway API/SSE
  ├── 127.0.0.1:8766  Context
  └── 127.0.0.1:8768  Access control (api-key, 외부 비노출)
127.0.0.1:8769  speech bridge (BuzzASR)
```

- 443을 여는 것은 Caddy뿐이고 `bind 10.8.1.69`로 해당 인터페이스에만 바인딩된다.
- Caddy는 `auto_https disable_redirects`로 `:80`을 잡지 않는다. 기존 nginx(`:80`)와 8106 설치 페이지(`http.server`)는 그대로 둔다.
- 공유기 NAT/포트포워딩에 443을 추가하지 않는다. 외부에서 `https://10.8.1.69`에 직접 닿지 않고 WireGuard VPN 안에서만 닿는다.

## Caddy HTTPS 설정

스크립트 기본값이 위 기존 인증서를 자동 선택한다.

```sh
cd ~/workspace/momo-agent
Scripts/linux-port/https-ingress.sh up      # 기본: baby-photos/cert.pem + key.pem 재사용
Scripts/linux-port/https-ingress.sh status
Scripts/linux-port/https-ingress.sh down
```

생성되는 `~/workspace/momo-data/runtime/linux-port/Caddyfile`:

```caddyfile
{
	admin off
	auto_https disable_redirects
	persist_config off
}
https://10.8.1.69 {
	bind 10.8.1.69
	tls /home/wjdtkdtls/.openclaw/workspace/baby-photos/cert.pem /home/wjdtkdtls/.openclaw/workspace/baby-photos/key.pem
	reverse_proxy 127.0.0.1:8767 {
		flush_interval -1
	}
}
```

`https-ingress.sh up` 동작:

1. 기본 cert/key(또는 `MOMO_TLS_CERT`/`MOMO_TLS_KEY`, `MOMO_SHARED_CERT`/`MOMO_SHARED_KEY`) 선택
2. Caddyfile 생성 + `caddy validate`
3. Caddy 기동 후 `https://10.8.1.69/pair/identity` 확인
4. ufw 규칙 추가(가능할 때)
5. Access control에 `provider=external`, `endpoint=https://10.8.1.69` 설정 + `/tunnel/start`
6. Access `/status`가 `connected`가 될 때까지 대기

`start-hub.sh`는 Access provider가 `external`+enabled이고 Caddyfile이 있으면 Caddy를 자동 재기동하고, `stop-hub.sh`는 Caddy도 함께 정지한다. 현재 허브와 Caddy는 부팅 자동 기동을 위해 systemd --user `momo-hub.service`로 관리된다(자세한 내용 [systemd-user.md](systemd-user.md)).

### ufw / 443 충돌 확인

```sh
sudo ufw allow from 10.32.0.0/24 to any port 443 proto tcp comment 'MoMo hub HTTPS (WireGuard VPN)'
sudo ufw allow from 10.8.1.0/24 to any port 443 proto tcp comment 'MoMo hub HTTPS (LAN)'
```

이 머신 확인 결과:

```text
$ sudo ss -ltnp | grep ':443 '
LISTEN 0 4096 10.8.1.69:443 0.0.0.0:* users:(("caddy",pid=...,fd=3))
$ ss -ltnp | grep -E ':(80|8106|876[5-9]) '
0.0.0.0:80            nginx
0.0.0.0:8106          python3 -m http.server .../install-site
127.0.0.1:8765..8769  MoMo hub/Access/speech
```

- 기존에 443을 쓰던 서비스는 없었고, 지금은 Caddy만 `10.8.1.69:443`을 점유한다.
- 80(nginx), 8106(설치 페이지), 8765~8769(loopback)는 건드리지 않았다.
- `ufw` 규칙은 `10.32.0.0/24`와 `10.8.1.0/24` 두 개다.

## 초대/페어링

```sh
Scripts/linux-port/invite.py --qr /tmp/momo-ip-pair.png --wait 300
```

- 실제 페이로드:

```json
{"version":1,"application":"MoMoAgent","invitation_id":"<uuid>","endpoint":"https://10.8.1.69","instance_id":"<uuid>","expires":...}
```

  - `endpoint=https://10.8.1.69` (path 없음), `network`/`relay_code` 없음.
- iPhone TestFlight 앱: 연결 메뉴 → **자체 서버(自建服务器)** → QR 스캔 → 앱의 6자리 코드 확인 → `invite.py`(또는 이후 웹 UI)에서 승인.
- iPhone은 이미 기존 인증서를 신뢰하고 있으므로 별도 CA 프로파일 설치가 필요 없다. (분실/초기화한 기기는 아기사진관 1226 HTTPS 때 쓴 인증서를 다시 설치하면 된다.)
- 앱은 승인 후 `connection`을 받아 `GET /v1/capabilities`와 `GET /context/v1/status`를 검증한다.

로컬 검증:

```sh
Scripts/linux-port/pair_check.py --base https://10.8.1.69
```

## 이 머신 검증 결과

| 항목 | 결과 |
| --- | --- |
| Caddyfile `tls` | `/home/wjdtkdtls/.openclaw/workspace/baby-photos/cert.pem` + `key.pem` |
| 실제 서빙 인증서 | serial `0A2FEBAF276B1C3053F345971F30B6A3654F4CD1`, `CN=10.8.1.69`, `SAN IP:10.8.1.69` — cert.pem과 일치 |
| Caddy | `10.8.1.69:443` 리스닝, Access `127.0.0.1:8767`로 프록시 |
| 443 충돌 | 없음 (`ss -ltnp`: 443=caddy, 80=nginx, 8106=http.server, 8765~8769=loopback) |
| Access tunnel | `state=connected`, `mode=external`, `endpoint=https://10.8.1.69` |
| 초대 payload | `endpoint=https://10.8.1.69`, `network`/`relay_code` 없음 |
| QR | 488×488 PNG 생성 |
| 시스템 trust curl | `curl https://10.8.1.69/pair/identity` 200 (`--cacert` 없이) |
| `pair_check.py --base https://10.8.1.69` | **PASS** (invite → approve → capabilities → context status → snapshot → sources → revoke) |
| HTTPS snapshot / SSE | snapshot 200, `/momo/v1/conversation/subscribe` HTTP/2 `text/event-stream` 수신 |
| capabilities | `momo_connection.direct_endpoints=[{"base_url":"https://10.8.1.69","data_url":"https://10.8.1.69/context"}]` |
| ufw | `443/tcp ALLOW 10.32.0.0/24`, `443/tcp ALLOW 10.8.1.0/24` |
| 새 CA/프로파일 | 없음. 시스템 trust의 `momo-hub-ca.crt`와 8106의 `momo-hub-ca.*` 제거, 기존 `internal-10-8-1-69.crt`만 사용 |
| 실기기 | 실제 iPhone 페어링·승인·tunnel connected 성공(사용자 확인). 실제 WireGuard 클라이언트 경유 443 접근 확인됨 |

## B안(relay) 조사

- `Deploy/relay` Go 서버는 Docker로 빌드 성공, `/healthz`=`{"agents":0,"ok":true}` 확인.
- 프로토콜: hub가 `wss://<relay>/agent?th=<sha256(routingToken)>`로 `register`, iPhone이 `wss://<relay>/c/<routingToken>/__alma_e2e__`로 접속해 `relay-e2e/v1` E2EE 핸드셰이크/HTTP 멀티플렉싱.
- 리눅스 쪽 relay 호스트 루프는 Swift `NativeRelayHost`에만 있고 Python은 상태 보관(`relay_access.py`)과 암호(`relay_crypto.py`)만 있다. relay를 쓰려면 Python WSS 호스트 포팅이 필요하다.
- relay URL도 HTTPS 신뢰 인증서가 필요하고 도메인/호스트명이 필요할 수 있어, VPN 내부 IP HTTPS보다 구성요소가 많다. 나중에 VPN 없이 쓰고 싶을 때 후보.

## 선택지: 나중에 도메인을 쓴다면 (현재는 RouterOS 손 안 댐)

- hEX Winbox: IP → DNS → Static → + → Name=`<도메인>`, Address=`10.8.1.69`, TTL=`1d`, Comment=`MoMo hub`, Apply.
- RouterOS 터미널 복사용:

```text
/ip dns static remove [find name="<도메인>"]
/ip dns static add name="<도메인>" address=10.8.1.69 ttl=1d comment="MoMo hub"
/ip dns static print where name="<도메인>"
```

- Caddy DNS-01(예: DuckDNS): `install-caddy-dns.sh github.com/caddy-dns/duckdns`, `caddy.env`에 `DUCKDNS_API_TOKEN=...`, `MOMO_DOMAIN=<도메인> MOMO_CADDY_DNS='duckdns {env.DUCKDNS_API_TOKEN}' https-ingress.sh up`.
- 현재 IP 구성에서는 RouterOS 변경이 전혀 없다.

## 운영 메모

- 기존 인증서는 **2027-02-28 13:46:39 UTC** 만료다. 같은 인증서를 계속 쓰고, 만료 전에 교체/신뢰 갱신이 필요하다.
- 새 CA를 만들지 않으므로 iPhone 프로파일 재배포는 없다. 8106 설치 페이지도 기존 그대로 둔다.
- 이전에 만든 사설 CA 테스트 파일(`momo-hub-ca.*`, `runtime/linux-port/tls/*`)은 정리했다. `make-private-ca.sh`는 인증서를 잃어버렸을 때만 쓰는 선택적 fallback이다.
- `ip_forwarding`/포트포워딩은 필요 없다. WireGuard VPN 클라이언트가 `https://10.8.1.69`로 직접 접속한다.
