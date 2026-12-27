# JARTIC traffic-regulation data

出典：「交通規制情報」（公益財団法人日本道路交通情報センター）
（https://www.jartic.or.jp/service/opendata/）（2026年12月27日に利用）を加工して作成。

- Source data: 2026年10月分, updated 2026-12-01, prefecture ZIPs.
- Processing: extracted 一時停止 (code 63), 信号機 (98), 車両進入禁止 (13),
  一方通行 (11) / 通行禁止 (5, 8), 最高速度 (112) into compact binary
  files under /data/jartic/ (stop/signal/noentry/oneway/speed .bin).
- Terms: commercial use and redistribution allowed with attribution
  and processing notice (CC BY compatible).
- Monthly updates: rebuild and replace /data/jartic files; code unchanged.
- Log-only daemon (jartic_daemon.py) records lookups to cloudlog.
  No control/warning use until onroad validation and Task judgment.
