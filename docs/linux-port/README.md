# MoMo Agent 리눅스 허브 스파이크

날짜: 2026-12-28 (Asia/Seoul)
대상: `Miri-Labs/MoMo-Agent` 현재 `main` 스냅샷, 리눅스 x86_64 머신 `10.8.1.69`, GPU 없음

## 결론

Mac 앱 없이 리눅스에서 **Python 게이트웨이 + Context 서버 + Access 서버 + 음성 브리지**만으로 허브가 뜬다. 이 머신에서 다음을 실제로 확인했다.

- `momo_agent.py serve`(Python 3.14 + dsh superagent)로 API `:8765`와 Context `:8766` 정상 기동
- `Apps/MacApp/Access/access_server.py`를 같은 runtime venv로 실행해 public `:8767` / control `:8768` 정상 기동
- 페어링 초대 → iPhone과 같은 `/pair/requests` → 6자리 코드 로컬 승인 → `/pair/requests/{id}`의 `connection` 수신 → `/v1/capabilities` → `/context/v1/status` → `/momo/v1/conversation/snapshot` → `/context/v1/sources` 통과
- Access를 통해 실제 vLLM 모델로 채팅 메시지 전송 및 SSE 응답 수신
- `AudioSetAST`/MOSS CoreML 대신 BuzzASR(`10.8.1.70:12301`)을 `MacSpeechHTTPServer` 계약으로 감싼 브리지로 오디오 청크 업로드 → VAD → 전사 → `sources`/`spans` 저장까지 end-to-end 통과
- 화자 임베딩 `/internal/v1/embed`는 sherpa-onnx 3D-Speaker CAM++(192-d L2)를 **cmp170hx(10.8.1.70):12302 systemd 서비스로 오프로드**해 구현. 허브 `POST /v1/voiceprints/profiles/{id}/samples` 등록 200 확인
- 리눅스 Swift 6.0으로는 현재 Swift 패키지들이 그대로 빌드되지 않음(툴체인 6.2 필요, CoreML 패키지는 Apple 전용). **허브 자체에는 Swift가 필요 없다.**

아직 없는 것: 실제 iPhone 화자 등록 재시도(페어링은 실기기 성공 확인, enroll 경로는 서버측 200 확인), CoreML 수준의 다화자 분리/전사 화자 임베딩 매칭/어쿠스틱 태깅, 웹 UI.

## 빠른 시작

```sh
cd /path/to/momo-agent

# 1) 최초 1회: 데이터 디렉터리 초기화 + 런타임 준비
uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py init --data-dir ~/workspace/momo-data
# profile/config.yaml, profile/.env (OPENAI_API_KEY) 설정 후
uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py prepare --data-dir ~/workspace/momo-data

# 2) 화자 임베딩 서비스 배포 (cmp170hx 10.8.1.70 CPU, systemd momo-embed.service :12302)
Scripts/linux-port/deploy-remote-embed.sh
#    (.69 로컬 fallback이 필요할 때만: Scripts/linux-port/setup-speaker-embedding.sh)

# 3) 허브 기동 (게이트웨이 + Access + BuzzASR 브리지)
Scripts/linux-port/start-hub.sh

# 4) 로컬 루프백 페어링 계약 자가검증 (iPhone과 같은 HTTP 경로, 테스트 기기 자동 승인/폐기)
Scripts/linux-port/pair_check.py

# 5) Caddy HTTPS https://10.8.1.69:443 -> Access 127.0.0.1:8767, Access external 연결
#    기존 baby-photos/cert.pem + key.pem 재사용 (새 CA/프로파일 배포 없음)
Scripts/linux-port/https-ingress.sh up

# 6) 부팅 자동 기동 (systemd --user unit, Caddy 포함, Restart=always)
#    현재 수동 허브를 내리고 systemd 서비스로 전환한다
Scripts/linux-port/install-systemd-user.sh --now

# 7) QR 초대 → TestFlight 앱(자체 서버 모드)에서 스캔 → 6자리 코드 승인
Scripts/linux-port/invite.py --qr /tmp/momo-pair.png --wait 300
```

WireGuard VPN 경로의 전체 설계·기존 인증서 재사용/ufw/검증 결과는 [vpn-https.md](vpn-https.md)에 정리했다. 기존 `baby-photos/cert.pem`이 이미 iPhone과 리눅스 trust store에 등록되어 있어 새 CA/프로파일 배포나 8106 페이지 수정이 필요 없다. 실제 iPhone TestFlight 페어링·승인·tunnel 연결은 사용자 실기기 테스트로 성공했다. iPhone 앱이 받는 세 가지 연결 방식은 [iphone-testflight-hub.md](iphone-testflight-hub.md)에 정리했다.

## 문서 지도

| 문서 | 다루는 내용 |
| --- | --- |
| [mac-only-inventory.md](mac-only-inventory.md) | 남은 Mac 전용 코드/모델/서비스 목록과 리눅스 대체 경로 |
| [iphone-testflight-hub.md](iphone-testflight-hub.md) | TestFlight iPhone 앱의 페어링·검증·필요 엔드포인트와 허브 최소 노출 경로 |
| [vpn-https.md](vpn-https.md) | WireGuard VPN 경로: 기존 자체 서명 인증서 재사용 IP SAN HTTPS(A) vs relay(B), Caddy/ufw/페어링 검증 |
| [linux-runtime.md](linux-runtime.md) | 이 머신에서 실제 실행한 명령, 포트, 로그, 검증 결과, Swift 툴체인 조사 |
| [systemd-user.md](systemd-user.md) | systemd --user 유닛(`momo-hub.service`) 상시화, linger, stop/start·장애 재기동 검증 |
| [korean-speaker-labels.md](korean-speaker-labels.md) | 익명 화자 라벨 `说话人 N` → `화자 N` 코드/DB/프롬프트 마이그레이션과 검증 |
| [speech-pipeline.md](speech-pipeline.md) | BuzzASR / MOSS CPU·ONNX 대안, 화자분리, `MacSpeechHTTPServer` 호환 계약 |
| [web-ui-plan.md](web-ui-plan.md) | Mac SwiftUI 대체 웹 UI 범위와 MVP 단계, 사용할 API |

## 스크립트

| 파일 | 역할 |
| --- | --- |
| [start-hub.sh](../../Scripts/linux-port/start-hub.sh) | 게이트웨이(`P`), Access(`P+2`/`P+3`), BuzzASR 브리지(`P+4`), Caddy(443)를 없으면 기동. `MOMO_HUB_SUPERVISE=1`이면 foreground 감시(systemd용) |
| [stop-hub.sh](../../Scripts/linux-port/stop-hub.sh) | `start-hub.sh`가 띄운 프로세스만 PID 파일로 종료(Caddy 포함). systemd ExecStop에서도 사용 |
| [install-systemd-user.sh](../../Scripts/linux-port/install-systemd-user.sh) | `momo-hub.service`를 `~/.config/systemd/user`에 설치, enable, linger, `--now`로 전환 |
| [migrate_speaker_labels.py](../../Scripts/linux-port/migrate_speaker_labels.py) | 기존 `context.sqlite`/메모리 볼트 `.md`의 `说话人 N` 라벨을 `화자 N`으로 백업 후 마이그레이션 |
| [momo-hub.service](../../Scripts/linux-port/momo-hub.service) | systemd --user 유닛 템플릿 (`ExecStart=start-hub.sh`, `ExecStop=stop-hub.sh`, `Restart=always`) |
| [invite.py](../../Scripts/linux-port/invite.py) | Access control API로 페어링 초대 생성, QR PNG(`qrencode`), 대기 중인 기기 승인 |
| [pair_check.py](../../Scripts/linux-port/pair_check.py) | 루프백 또는 `--base https://...` HTTPS 경로로 페어링부터 snapshot까지 계약 검증 후 테스트 기기 폐기 |
| [speech_bridge_buzz.py](../../Scripts/linux-port/speech_bridge_buzz.py) | BuzzASR + 에너지 VAD + `/internal/v1/embed`(cmp170hx :12302 호출, 로컬 모델 fallback)를 제공하는 스파이크 브리지 |
| [setup-speaker-embedding.sh](../../Scripts/linux-port/setup-speaker-embedding.sh) | (로컬 fallback) runtime venv에 `sherpa-onnx==2.0.4` 설치 + CAM++ ONNX 모델 다운로드(sha256 검증) |
| [deploy-remote-embed.sh](../../Scripts/linux-port/deploy-remote-embed.sh) | cmp170hx에 원격 임베딩 서비스 배포(SSH: venv/model/토큰, systemd `momo-embed.service` :12302) |
| [remote_embed_server.py](../../Scripts/linux-port/remote_embed_server.py) | cmp170hx에서 도는 CAM++ 192-d `/embed` HTTP 서비스 코드 |
| [momo-embed.service](../../Scripts/linux-port/momo-embed.service) | cmp170hx systemd 유닛 |
| [make-private-ca.sh](../../Scripts/linux-port/make-private-ca.sh) | (선택 fallback) 사설 CA와 SAN IP:10.8.1.69 서버 인증서·iOS `.mobileconfig` 생성. 현재는 기존 `baby-photos` 인증서를 재사용하므로 호출하지 않음 |
| [https-ingress.sh](../../Scripts/linux-port/https-ingress.sh) | 기존 `baby-photos/cert.pem`+`key.pem`으로 Caddy를 `https://10.8.1.69:443`에 띄워 Access `127.0.0.1:8767`로 프록시 + Access external tunnel 연결 + ufw 443 규칙 |
| [install-caddy-dns.sh](../../Scripts/linux-port/install-caddy-dns.sh) | (선택지) DNS-01 provider 모듈이 포함된 Caddy를 `/usr/local/bin/caddy`에 설치 + 443 바인딩 capability 설정 |
| [expose-tailnet.sh](../../Scripts/linux-port/expose-tailnet.sh) | (미사용 선택지) 호스트 Tailscale IP의 `:8767`을 포워딩하고 Access를 embedded-tailscale 상태로 유지 |

스크립트는 실험용 최소 구현이며, 데이터 디렉터리의 기본값은 `~/workspace/momo-data`다(`MOMO_DATA_DIR`로 변경). 기본 포트는 데이터 디렉터리의 `connection.json`을 따른다. 현재 메인 경로인 VPN+HTTPS는 커스텀 포트/https URL도 허용하지만, 선택지로 남겨 둔 tailscale 경로는 `8767` 포트를 하드코딩하므로 기본 포트 `8765`가 필요하다.

## 이번 스파이크에서 남긴 데이터

실제 검증 때문에 `~/workspace/momo-data`에 다음 흔적이 남는다.

- Context 소스 1건(`/usr/share/sounds/alsa/Front_Left.wav`를 16kHz mono WAV로 올린 chunk, 전사 `front left`)
- 대화 1턴(사용자 1 + 어시스턴트 1)
- `access/devices.sqlite3`에 revoked 테스트 기기 여러 개

원하지 않으면 데이터 디렉터리를 새로 초기화하거나 해당 API/DB에서 정리하면 된다.

## 주요 리스크와 다음 결정

1. **iPhone 노출 (확정: 도메인/RouterOS 변경/Tailscale 미사용)**: 집 WireGuard VPN(`10.32.0.x` → LAN `10.8.1.0/24`)으로만 `10.8.1.69`에 붙는다. `https://10.8.1.69:443`에 기존 `baby-photos/cert.pem`(CN=10.8.1.69, SAN IP:10.8.1.69, 2027-02-28 만료)을 재사용한다. 이미 iPhone과 리눅스 trust store에 신뢰되어 프로파일 배포가 필요 없고, 포트포워딩/외부 인바운드도 없다. 실제 iPhone 페어링은 사용자 확인으로 성공했고, 화자 등록 실기기 재시도가 남아 있다. 자세한 내용은 [vpn-https.md](vpn-https.md).
2. **화자/임베딩**: 스파이크 브리지는 모든 구간을 `S01`로 두고 `/embed`를 501로 돌려준다. 화자 분리·화자 프로필·음성인식 등록이 필요하면 [speech-pipeline.md](speech-pipeline.md)의 MOSS ONNX 또는 ReDimNet2+ ONNX가 다음 단계다.
3. **CoreML 품질**: BuzzASR은 한국어 전용으로 알려져 있으나 이번 스파이크에서는 영어 샘플 1건으로 계약만 검증했다. 한국어·다화자·긴 오디오 품질 비교는 별도 실측이 필요하다.
4. **프로세스 관리**: `momo-hub.service`(systemd --user)를 enable+linger하여 부팅 자동 기동·장애 재시동을 구성했다. 자세한 검증과 `systemctl --user` 사용법은 [systemd-user.md](systemd-user.md).
5. **라이선스**: 원본은 AGPL-3.0. 이 스파이크의 추가 파일도 같은 저장소 라이선스를 따른다. 외부 모델/도구(MOSS Apache-2.0 등)의 라이선스는 배포 전에 별도로 확인한다.
