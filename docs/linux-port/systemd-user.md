# systemd --user 자동 기동 (허브 상시화)

날짜: 2026-12-28
대상: `10.8.1.69` Linux 허브 — gateway(`:8765`), Context(`:8766`), Access(`:8767/:8768`), speech bridge(`:8769`), Caddy(`10.8.1.69:443`)

## 유닛

저장소의 [momo-hub.service](../../Scripts/linux-port/momo-hub.service)를 `~/.config/systemd/user/momo-hub.service`에 설치한다.

```ini
[Unit]
Description=MoMo Agent Linux hub (gateway, context, access, speech bridge, Caddy)
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/wjdtkdtls/workspace/momo-agent
Environment=MOMO_HUB_SUPERVISE=1
ExecStart=/home/wjdtkdtls/workspace/momo-agent/Scripts/linux-port/start-hub.sh
ExecStop=/home/wjdtkdtls/workspace/momo-agent/Scripts/linux-port/stop-hub.sh
Restart=always
RestartSec=3
TimeoutStopSec=40

[Install]
WantedBy=default.target
```

- `start-hub.sh`는 `MOMO_HUB_SUPERVISE=1`이면 모든 허브 프로세스를 기동한 뒤 foreground에서 5초마다 PID 파일을 감시한다. 어느 프로세스가 죽으면 exit 1로 끝나고, systemd의 `Restart=always`가 `RestartSec=3` 후 서비스를 다시 시작한다. 재시작 시 `start-hub.sh`는 이미 살아 있는 프로세스는 건드리지 않고 죽은 것만 다시 띄운다.
- `stop-hub.sh`는 `stopping` 마커를 만들고 Caddy → speech → Access → gateway 순으로 종료한다. 슈퍼바이저는 마커를 보고 정상 종료(exit 0)하므로 `systemctl --user stop`이 `failed`로 남지 않는다.
- **Caddy는 유닛에 포함된다.** `start-hub.sh`는 `access/provider.json`이 `provider=external`+`enabled=true`이고 `runtime/linux-port/Caddyfile`이 있으면 Caddy(`10.8.1.69:443`)를 자동으로 시작하고 `caddy.pid`를 감시 대상에 넣는다. Caddy 프로세스는 `momo-hub.service`의 cgroup 안에 있다.
- cmp170hx(`10.8.1.70`)의 화자 임베딩 서비스는 별도 머신의 **system 서비스** `momo-embed.service`(`:12302`)이며 이 유닛에 포함되지 않는다. `.69` 브리지는 원격 실패 시 로컬 모델로 fallback한다.

## 설치/활성화

```sh
cd ~/workspace/momo-agent
Scripts/linux-port/install-systemd-user.sh --now
```

스크립트가 하는 일:

1. `~/.config/systemd/user/momo-hub.service` 작성(저장소 경로 반영)
2. `systemctl --user daemon-reload` + `enable`
3. linger 확인/활성화(이미 `Linger=yes`였음) — `<user>@.service`가 부팅 시에도 사용자 서비스를 시작하게 함
4. `--now`면 기존 수동 허브를 `stop-hub.sh`로 내리고 `systemctl --user start momo-hub.service`

수동 확인:

```sh
systemctl --user status momo-hub.service
systemctl --user is-enabled momo-hub.service   # enabled
systemctl --user is-active momo-hub.service    # active
loginctl show-user "$USER" -p Linger           # Linger=yes
journalctl --user -u momo-hub.service -f
```

참고:

- 유닛이 활성일 때는 `systemctl --user stop/restart`를 쓴다. `stop-hub.sh`를 직접 실행하면 systemd가 `Restart=always`로 다시 시작할 수 있다. 수동 개발 중에는 `systemctl --user stop momo-hub.service` 후에 `start-hub.sh`/`stop-hub.sh`를 직접 써도 된다.
- `start-hub.sh`/`stop-hub.sh`의 개별 서비스 로그는 계속 `~/workspace/momo-data/runtime/linux-port/*.log`에 남는다. 유닛 자체의 시작/종료/재시작 로그는 `journalctl --user -u momo-hub.service`에 남는다.

## 이 머신 검증 결과

| 확인 | 결과 |
| --- | --- |
| unit | `enabled`, `active (running)` |
| linger | `Linger=yes` |
| cgroup | gateway, dsh, Access, speech bridge, Caddy, supervisor가 모두 `momo-hub.service` cgroup 안에 있음 |
| `systemctl --user stop` | 모든 포트(443, 8765~8769) 내려가고 `is-active=inactive`, `is-failed=inactive` |
| `systemctl --user start` | 8765 `/health` = `{"status":"ok","engine":"superagent","dsh_ready":true}` |
| | 8766 Context status 200 (workspace 일치, `source_sync=true`, `memory_writer="SuperAgent"`) |
| | 8769 speech health `buzzasr+energy-vad`, `redimnet_available=true`, `embed_mode=remote` |
| | `https://10.8.1.69/pair/identity` 200 |
| | Access `/status`: `agent_online=true`, `tunnel.state=connected`, `endpoint=https://10.8.1.69` |
| 장애 재기동 | speech bridge PID를 kill → 5초 내 supervisor 감지 → systemd가 약 3초 후 `start-hub.sh` 재실행(새 MainPID), speech/8765/HTTPS/Access 모두 다시 정상 |
| 실제 재부팅 | **미실시** (리부트 없이 unit enable + linger + stop/start + 장애 재기동으로 검증) |

## 남은 참고

- 재부팅 시에는 사용자 systemd 인스턴스가 linger로 떠 있고 `default.target`의 `momo-hub.service`가 gateway/access/speech/Caddy를 시작한다. 네트워크가 아직 준비되지 않았으면 gateway/원격 임베딩 첫 요청이 잠시 실패할 수 있으나, 게이트웨이와 브리지는 자체 재시도/fallback을 갖는다.
- Caddy 인증서는 기존 `baby-photos` cert/key를 재사용한다(만료 2027-02-28). 만료 전에 교체해야 한다.
- Caddy가 `provider.json`이 external+enabled일 때만 자동 기동되므로, `https-ingress.sh down`으로 tunnel을 끄면 재부팅 후 Caddy도 올라오지 않는다. 다시 켜려면 `https-ingress.sh up`.
