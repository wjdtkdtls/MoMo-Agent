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
- 리눅스 Swift 6.0으로는 현재 Swift 패키지들이 그대로 빌드되지 않음(툴체인 6.2 필요, CoreML 패키지는 Apple 전용). **허브 자체에는 Swift가 필요 없다.**

아직 없는 것: iPhone용 외부 노출(같은 LAN의 평문/자체 서명 HTTPS는 TestFlight 앱이 받지 않음), CoreML 수준의 다화자/화자임베딩/어쿠스틱 태깅, 웹 UI.

## 빠른 시작

```sh
cd /path/to/momo-agent

# 1) 최초 1회: 데이터 디렉터리 초기화 + 런타임 준비
uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py init --data-dir ~/workspace/momo-data
# profile/config.yaml, profile/.env (OPENAI_API_KEY) 설정 후
uv run --no-project --python 3.14 Apps/MacApp/Runtime/momo_agent.py prepare --data-dir ~/workspace/momo-data

# 2) 허브 기동 (게이트웨이 + Access + BuzzASR 브리지)
Scripts/linux-port/start-hub.sh

# 3) 로컬 루프백 페어링 계약 자가검증 (iPhone과 같은 HTTP 경로, 테스트 기기 자동 승인/폐기)
Scripts/linux-port/pair_check.py

# 4) 실제 iPhone TestFlight용 노출 (Tailscale이 10.8.1.69에 설치·로그인되어 있을 때)
Scripts/linux-port/expose-tailnet.sh          # 다른 터미널에서 계속 실행
# 새 터미널:
Scripts/linux-port/invite.py --qr /tmp/momo-pair.png --wait 300
```

`expose-tailnet.sh`와 `invite.py`의 실제 iPhone 스캔은 이 문서 작성 환경에 Tailscale이 없어 미검증이다. iPhone 앱이 받는 세 가지 연결 방식과 최소 경로는 [iphone-testflight-hub.md](iphone-testflight-hub.md)에 정리했다.

## 문서 지도

| 문서 | 다루는 내용 |
| --- | --- |
| [mac-only-inventory.md](mac-only-inventory.md) | 남은 Mac 전용 코드/모델/서비스 목록과 리눅스 대체 경로 |
| [iphone-testflight-hub.md](iphone-testflight-hub.md) | TestFlight iPhone 앱의 페어링·검증·필요 엔드포인트와 허브 최소 노출 경로 |
| [linux-runtime.md](linux-runtime.md) | 이 머신에서 실제 실행한 명령, 포트, 로그, 검증 결과, Swift 툴체인 조사 |
| [speech-pipeline.md](speech-pipeline.md) | BuzzASR / MOSS CPU·ONNX 대안, 화자분리, `MacSpeechHTTPServer` 호환 계약 |
| [web-ui-plan.md](web-ui-plan.md) | Mac SwiftUI 대체 웹 UI 범위와 MVP 단계, 사용할 API |

## 스크립트

| 파일 | 역할 |
| --- | --- |
| [start-hub.sh](../../Scripts/linux-port/start-hub.sh) | 게이트웨이(`P`), Access(`P+2`/`P+3`), BuzzASR 브리지(`P+4`)를 없으면 기동. 이미 정상인 포트는 건드리지 않음 |
| [stop-hub.sh](../../Scripts/linux-port/stop-hub.sh) | `start-hub.sh`가 띄운 프로세스만 PID 파일로 종료 |
| [invite.py](../../Scripts/linux-port/invite.py) | Access control API로 페어링 초대 생성, QR PNG(`qrencode`), 대기 중인 기기 승인 |
| [pair_check.py](../../Scripts/linux-port/pair_check.py) | 루프백으로 페어링부터 snapshot까지 계약 검증 후 테스트 기기 폐기 |
| [speech_bridge_buzz.py](../../Scripts/linux-port/speech_bridge_buzz.py) | BuzzASR + 에너지 VAD로 `/internal/v1/*`를 제공하는 스파이크 브리지 |
| [expose-tailnet.sh](../../Scripts/linux-port/expose-tailnet.sh) | 호스트 Tailscale IP의 `:8767`을 `127.0.0.1:8767`로 포워딩하고 Access를 embedded-tailscale 상태로 유지 |

스크립트는 실험용 최소 구현이며, 데이터 디렉터리의 기본값은 `~/workspace/momo-data`다(`MOMO_DATA_DIR`로 변경). 기본 포트는 데이터 디렉터리의 `connection.json`을 따른다. 단, 현재 코드는 tailscale 페어링 엔드포인트를 **`8767` 포트로 하드코딩**하므로 기본 포트 `8765`(Access `8767`)여야 embedded-tailscale 경로가 동작한다.

## 이번 스파이크에서 남긴 데이터

실제 검증 때문에 `~/workspace/momo-data`에 다음 흔적이 남는다.

- Context 소스 1건(`/usr/share/sounds/alsa/Front_Left.wav`를 16kHz mono WAV로 올린 chunk, 전사 `front left`)
- 대화 1턴(사용자 1 + 어시스턴트 1)
- `access/devices.sqlite3`에 revoked 테스트 기기 여러 개

원하지 않으면 데이터 디렉터리를 새로 초기화하거나 해당 API/DB에서 정리하면 된다.

## 주요 리스크와 다음 결정

1. **iPhone 노출**: 현재 소스의 TestFlight 앱은 `tailscale`(내장 Tailnet), `relay`, 또는 공인 신뢰 HTTPS(`自建服务器`)만 받는다. 같은 Wi-Fi용 `https://10.8.1.69:...` 자체 서명 인증서는 받지 않는다. 가장 빠른 길은 리눅스에 Tailscale을 설치하고 `expose-tailnet.sh`를 쓰는 것이다.
2. **화자/임베딩**: 스파이크 브리지는 모든 구간을 `S01`로 두고 `/embed`를 501로 돌려준다. 화자 분리·화자 프로필·음성인식 등록이 필요하면 [speech-pipeline.md](speech-pipeline.md)의 MOSS ONNX 또는 ReDimNet2+ ONNX가 다음 단계다.
3. **CoreML 품질**: BuzzASR은 한국어 전용으로 알려져 있으나 이번 스파이크에서는 영어 샘플 1건으로 계약만 검증했다. 한국어·다화자·긴 오디오 품질 비교는 별도 실측이 필요하다.
4. **프로세스 관리**: Mac 앱이 런타임 수명, 업데이트, 알림, 권한을 관리한다. 리눅스에서는 `start-hub.sh`/`nohup` 또는 이후 systemd user 서비스로 대체해야 한다.
5. **라이선스**: 원본은 AGPL-3.0. 이 스파이크의 추가 파일도 같은 저장소 라이선스를 따른다. 외부 모델/도구(MOSS Apache-2.0 등)의 라이선스는 배포 전에 별도로 확인한다.
