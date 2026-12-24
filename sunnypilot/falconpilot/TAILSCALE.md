# FalconPilot Tailscale（停車中のみ）

目的: 外出先で不具合があったとき、停車中にスマホ経由で頼んで
Tailscale 経由で内部を確認・修正できるようにする。

## 安全条件（固定）

- `process_config.py` で `only_offroad` 登録。走行中は起動しない。
  ラッパーは SIGTERM で tailscaled 子プロセスも終了させる。
- userspace-networking 方式: TUN / iptables / ルーティングに触れない。
  Tailscale SSH（tailscaled 内蔵）で接続する。
- exit node・subnet route・Funnel は有効化しない。
- auth key はリポジトリに入れない。初回はログイン URL を
  オーナーがブラウザで承認する。
- tailnet ACL は最小化する: サポ側 → このデバイスの SSH のみ許可、
  デバイス → 他機器は到達不可。

## バイナリ配置（初回のみ、停車中・Wi-Fi）

公式 arm64 静的バイナリを `/data/tailscale/` に置く。
バージョンと SHA-256 は公式配布ページで確認してから渡す
（未確認の値をここに書かない）。

```sh
# デバイス上で（SSH、停車中）
mkdir -p /data/tailscale
cd /tmp
curl -LO https://pkgs.tailscale.com/stable/tailscale_<VERSION>_arm64.tgz
echo "<SHA256>  tailscale_<VERSION>_arm64.tgz" | sha256sum -c -
tar xzf tailscale_<VERSION>_arm64.tgz
cp tailscale_<VERSION>_arm64/tailscale tailscale_<VERSION>_arm64/tailscaled /data/tailscale/
chmod +x /data/tailscale/tailscale /data/tailscale/tailscaled
```

配置後、再起動（停車中）すると `only_offroad` で自動起動する。
バイナリが無い間はプロセス自体が登録されない。

## 初回承認

1. 停車中に起動すると `tailscale up --ssh` が走り、ログイン URL が
   `/data/tailscale/login-url.txt` に書かれる。
2. オーナーがその URL をブラウザで開いて承認する。
3. 状態は `/data/tailscale/tailscaled.state` に永続化される。
   `/data` が消える再インストール後は再承認が必要。
4. 管理画面で key expiry の設定を確認する。

## 運用

- 接続・修正・再起動は停車中（offroad）のみ。走行中は触らない。
- 修正は git コミット単位で戻せる形にし、停車中に再起動・
  起動確認まで済ませてから走行を再開する。
- ネット接続（Wi-Fi / テザリング）が前提。圏外では届かない。

DESK のみ。実機未検証。
