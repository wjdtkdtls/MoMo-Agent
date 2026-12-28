# Mac 전용 조각 목록

기준: 현재 저장소의 `main` 스냅샷(2026-12-28). "리눅스로 옮긴다"는 것은 허브를 Mac 앱 없이 돌린다는 뜻이고, iPhone/Apple Watch 앱은 TestFlight 빌드를 그대로 쓴다고 가정한다.

## 1. 이미 리눅스에서 그대로 도는 것

| 구성 | 위치 | 비고 |
| --- | --- | --- |
| 게이트웨이 런타임 | `Apps/MacApp/Runtime/momo_agent.py`, `superagent_gateway.py`, `superagent_runtime.py` | Python + Node dsh. `serve`가 `:P` API와 `ContextService`를 띄움 |
| Context/데이터 서버 | `Apps/MacApp/Context/context_server.py`, `audio_pipeline.py`, `context_store.py`, `voiceprint_store.py`, `momo_memory.py` 등 | `:P+1`. SQLite + 표준 HTTP. 음성은 외부 HTTP 브리지에 위임 |
| Access 서버 | `Apps/MacApp/Access/access_server.py`, `pairing_store.py`, `tunnel.py`, `relay_crypto.py` | `:P+2` public, `:P+3` control. 페어링/프록시/터널 상태 관리는 Python |
| Access 의존성 | runtime venv | runtime `requirements.lock`에 `aiohttp`, `aiortc`, `cryptography`가 이미 포함되어 별도 Access prepare 없이 실행됨 |
| 알림/진단 게이트웨이 | `Services/NotificationGateway`, `Services/DiagnosticsGateway` | 별도 배포하는 Python/Cloudflare 서비스. 허브 필수 아님 |

`P`는 `connection.json`의 `port`(현재 8765)다.

## 2. Mac/Apple 전용 컴포넌트

| 컴포넌트 | 위치 | 왜 Apple 전용인가 | 리눅스에서의 대체 |
| --- | --- | --- | --- |
| Mac 데스크톱 앱 전체 | `Apps/MacApp/Desktop/` (SwiftUI/AppKit) | 앱 수명주기, 설정, QR/승인 UI, 메뉴바/노치, 알림, 업데이트, 런타임 프로세스 관리. `DesktopModel.swift`가 `momo_agent.py serve`와 `access_server.py --native-relay`를 띄움 | 새 웹 UI + `Scripts/linux-port/start-hub.sh`(또는 systemd user unit) |
| CoreML 음성 서버 | `Packages/MoMoMacSpeech`, `Apps/MacApp/Desktop/MacSpeechHost.swift` | CoreML/ANE, Accelerate, AVFoundation, AudioToolbox, SoundAnalysis, Network. C++ ObjC++ 타깃(`-fobjc-arc`)과 Apple framework 링크. `:P+4`에서 `MacSpeechHTTPServer` 실행 | `MacSpeechHTTPServer`와 같은 HTTP 계약의 Python 서버. 스파이크로 BuzzASR 브리지 구현 |
| Silero VAD (CoreML) | `Packages/MoMoMacSpeech/Sources/MoMoMacSpeech/SileroVADRunner.swift` | CoreML. VAD가 없으면 전사 큐에 들어가지 않음 | Silero VAD ONNX(CPU) 또는 에너지 VAD(스파이크) |
| MOSS-Transcribe-Diarize 0.9B (CoreML) | `MOSSTranscriber.swift`, `MOSSCoreML/` | Whisper-medium encoder + VQ adaptor + Qwen3 0.6B decoder의 CoreML 변환본. 전사+타임스탬프+화자 태그+S01.. | BuzzASR(스파이크) 또는 MOSS PyTorch/ONNX CPU |
| ReDimNet2+ LMFT B6 (CoreML) | `ReDimNetVoiceEncoder.swift`, `ReDimNet2Plus/` | 192차원 화자 임베딩. 음성 지문 등록/매칭(`VoiceprintStore`)에 사용 | ReDimNet2+ ONNX CPU(또는 화자 임베딩 대체 모델). 스파이크는 미구현 |
| AudioSet AST (CoreML) | `AudioSetASTRunner.swift`, `AudioSetAST/` | 60초 청크의 음향 태그/장면 힌트. 없으면 `acoustic_status=skipped`로 계속 진행 | AST PyTorch/ONNX CPU(선택), 또는 생략 |
| LocalSyncServer (MoMoLink) | `Packages/MoMoAgentKit/Sources/MoMoLink/LocalSync/LocalSyncServer.swift` | `#if canImport(Network) && (os(iOS) or os(macOS))`. `NWListener`/`NWPathMonitor`/`SecRandomCopyBytes`로 Watch→iPhone 로컬 청크 수신(`/v1/ping`, `/v1/chunks`, `/v1/receipts-applied`, `/v1/reconcile`) | **허브로 옮길 필요 없음.** iPhone TestFlight 앱 안에서 계속 실행됨. 허브 연결은 Access API를 씀 |
| MoMoRecording/MoMoArchive/MoMoSpeech/MoMoAudioDSP | `Packages/MoMoAgentKit/Sources/` | WatchConnectivity, AVFoundation, CoreLocation, HealthKit, Sherpa ONNX xcframework 등. iPhone/Watch 로컬 캡처·ASR용 | iPhone 앱에 그대로 둠 |
| iPhone 클라이언트 | `Apps/iPhoneApp/`, `Packages/MoMoAgentAgentClient` | `URLSession`, CryptoKit, Network, Vision, ImageIO, WebRTC 등 | TestFlight 빌드를 그대로 사용 |
| Apple Watch 앱/위젯 | `Apps/WatchApp`, `Apps/WatchShared`, `Apps/WatchWidget` | watchOS | 그대로 사용 |
| Embedded Tailscale 노드 | `Vendor/TailscaleKit`, `Apps/ClientUI/Network/EmbeddedTailnet*.swift`, `TailnetLogin.swift` | Go `tsnet` c-archive + Swift xcframework. Mac/iPhone 앱이 Tailscale 계정에 로그인해 `http://100.x:8767` 엔드포인트를 만듦 | 리눅스 시스템 `tailscale` + `socat` 포워더(또는 향후 TailscaleKit Python 바인딩 빌드). `expose-tailnet.sh` 참고 |
| Native Relay Host | `Packages/MoMoAgentAgentClient/Sources/MoMoAgentClient/NativeRelayHost.swift`, `RelayCipher.swift`, `RelayTransport.swift` | `Network` + `URLSessionWebSocketTask` 기반 E2EE WSS 호스트. Python `relay_crypto.py`는 암호/상태 보관만 하고 WebSocket 루프는 없음 | 아직 리눅스 포트 없음. 초기에는 relay 미사용, 공인 HTTPS 또는 Tailscale 사용 |
| 데스크톱 제어/WebRTC | `Apps/MacApp/Desktop/DesktopControlHost.swift`, `DesktopVideoHost.swift`, `Access/desktop_control.py`, `rtc_transport.py` | Mac 화면 캡처/입력/오디오, Swift IPC 소켓(`/tmp/momo-desktop-<hash>/control.sock`), aiortc | 허브 MVP에서는 불필요. 웹 UI에 "Mac 화면 보기"를 넣을 때 별도 구현 |
| Apple PIM 도구 | `Apps/MacApp/Runtime/apple_pim.py`, `Desktop/DesktopPIMDriver.swift` | EventKit/Notes를 Swift 호스트 IPC 또는 `/usr/bin/osascript` JXA로 호출 | 리눅스에서는 사용 불가. 에이전트의 Reminders/Calendar/Notes 도구는 비활성 또는 오류 처리 필요 |
| macOS 썸네일/언어 | `conversation_store.py`의 `sips` 호출, `app_language.py`의 Mac 실행 언어 파일 | `sips`가 있으면 우선 사용 | `sips` 없으면 Pillow로 fallback(runtime lock에 포함). 언어는 환경변수/데이터 파일로 동작 |
| Mac 빌드/배포 | `Scripts/build-mac-dmg.py`, `bundle-mac-runtime.py`, `sign-mac-hardened.py`, `notarize`, `build-tailscale-kit.sh`, Xcode 프로젝트 | Xcode, 코드 서명, 공증, DMG | 리눅스 허브는 tarball/systemd 등 별도 배포 필요 |
| CoreML 변환/검증 도구 | `Tools/MOSSCoreML`, `ReDimNetCoreML`, `SileroVADCoreML`, `AudioSetASTCoreML`, `FunASRNanoCoreML`, `XASRCoreML`, `SpeechQuality` 등 | Apple framework/모델 변환 | 불필요. 단, 모델 자산의 원본 출처로 참고 |

## 3. Access/Context 서버 세부

- **Access 서버는 Python만으로 뜬다.** `access_server.py`는 `connection.json`의 `port`로 public=`port+2`, control=`port+3`을 연다. `pairing_store.py`는 SQLite 기반이며 Mac 의존성이 없다.
- **터널 모드 차이**
  - `embedded` (기본): 실제 Tailscale 노드는 Mac/iPhone 앱의 Swift `tsnet`이 담당. Python `EmbeddedTailscale`은 Mac 앱이 `/tunnel/embedded`로 보내는 상태(엔드포인트 `http://100.x:8767`)를 45초 lease로 보관만 한다. 리눅스에서는 `expose-tailnet.sh`가 이 상태를 대신 report한다.
  - `tailscale`: `tailscale_access.py`가 Tailscale CLI(`which tailscale`도 탐색)로 Serve HTTPS(`https://<host>.<tailnet>.ts.net:8767`)를 발견한다. CLI 자체는 리눅스에서도 가능하지만, 이 엔드포인트는 `network=nil`(HTTPS) 초대가 되고 iPhone 앱은 내장 Tailnet이 아닌 시스템 네트워크로 접속한다. TestFlight 앱의 내장 Tailnet만으로는 MagicDNS를 풀지 못할 수 있어 `embedded`가 더 안전하다.
  - `external`: 사용자가 제공한 HTTPS 인그레스. Python은 상태만 관리.
  - `relay`: `RelayTunnel`은 방 코드와 상태만 보관. 실제 WSS 연결은 `NativeRelayHost.swift`의 몫이라 리눅스 포트가 필요하다.
- **데스크톱 제어는 Mac 호스트가 없으면 `/desktop/v1/*`가 실패한다.** 채팅/전사/메모리에는 영향 없음.
- **Context 서버는 MacSpeech 브리지에만 의존한다.** `MOMO_SPEECH_URL`이 있으면 그 URL, 없으면 `P+4`를 본다. MOSS가 없으면 `/v1/transcriptions/status`의 `engine`은 연결 실패로 표시되지만, VAD/전사 요청은 실패한다.
- **PIM/Health**: 서버는 휴대폰이 동기화한 HealthKit/위치 데이터를 읽는다. Mac의 EventKit 읽기만 `apple_pim.py`가 담당한다.

## 4. 리눅스 허브 최소 구성 요약

```text
[Python gateway :8765] ── SSE/JSON ── [Access :8767 (public) / :8768 (control)]
        │                                      ▲
        └─ [Context :8766]                     │ Bearer device token (paired)
               │                               │
               └─ [Speech bridge :8769]        │
                      └─ BuzzASR/MOSS/ONNX     │
                                               │
                              [iPhone TestFlight]  ← Tailscale(권장) 또는 공인 HTTPS
```

필수로 새로 만들거나 대체할 것:

1. Access `:8767`을 iPhone이 닿게 노출 (Tailscale embedded 또는 공인 HTTPS) — 이번 스파이크는 스크립트로 대체
2. CoreML 음성 대체 (`P+4`) — 이번 스파이크는 BuzzASR 브리지
3. 페어링 QR 표시/승인 UI — 이번 스파이크는 `invite.py`, 이후 웹 UI
4. 프로세스 감독/로그/자동 시작 — 이번 스파이크는 `start-hub.sh`
5. 웹 UI — 아직 없음, [web-ui-plan.md](web-ui-plan.md)

허브에 굳이 옮기지 않아도 되는 것: LocalSyncServer, iPhone 로컬 ASR(Sherpa), 데스크톱 제어/WebRTC, Apple PIM, Mac 업데이터/서명, CoreML 모델 자산, Swift 패키지들.
