# NAS 部署指南

以群晖或其他能跑 Docker 的 NAS 为例。

## 1. 找到录像目录

小米摄像头存到 NAS 后，常见的目录是下面几种之一：

```text
/volume1/xiaomi/XiaomiCamera_00_<SN>/00_20260701000514_20260701001718.mp4
/volume1/xiaomi/XiaomiCamera_01_<SN>/0/00_….mp4          # 双通道
/volume1/xiaomi/xiaomi_camera_videos/<MAC>/2026070110/00M43S_1782871243.mp4
```

把 `INPUT_DIR` 挂到录像目录本身，或者它的上一级（这样多台摄像头可以一起处理）。

## 2. 准备输出目录

例如 `/volume1/xiaomi/合并小米录像`，运行后会自动生成：

```text
合并小米录像/
  日期录像/202607/20260701.mp4      # 全天合并
  延时摄影/202607/20260701.mp4      # 延时摄影
  合并进度.txt
  .merge-work/                       # 合并中间文件，做完自动清理
```

多台摄像头时，`日期录像/`、`延时摄影/` 下面会再按摄像头分子文件夹。

## 3. 修改 docker-compose.yml

```yaml
volumes:
  - /volume1/xiaomi:/data/input
  - /volume1/xiaomi/合并小米录像:/data/output
```

## 4. 先演练

```bash
docker compose build
docker compose run --rm -e RUN_MODE=once -e DRY_RUN=true xiaomi-camera-toolkit
```

确认扫描到的摄像头、天数、输出路径没问题。

## 5. 试做一天

```bash
docker compose run --rm -e RUN_MODE=once -e TARGET_DAY=20260701 xiaomi-camera-toolkit
```

看看 `日期录像/`、`延时摄影/` 里的成品是否满意。

## 6. 常驻运行

```bash
docker compose up -d
docker logs -f xiaomi-camera-toolkit
```

默认每天 06:00 处理前一天，并回头检查最近 7 天。第一次常驻运行时，如果最近 7 天都还没处理过，会依次补上，时间会长一些。

想一次性处理全部历史录像：

```bash
docker compose run --rm -e RUN_MODE=once xiaomi-camera-toolkit
```

## 7. 打开自动删除

确认成品没问题后，在 `docker-compose.yml` 里打开：

```yaml
DELETE_SOURCE: "true"
KEEP_DAYS: "15"          # 源录像保留 15 天
DAILY_KEEP_DAYS: "30"    # 全天合并保留 30 天；延时摄影很小，永久保留
```

## 低功耗 NAS 的建议

- 用默认的 `MERGE_MODE=keyframe`。4K HEVC 源，Celeron J1900 一天约 35 分钟。
- `MERGE_WORKERS` 保持 2。4 核低功耗 CPU 开到 4 反而更慢。
- ffmpeg 都以最低优先级运行，合并时 CPU 会显示满载，但不会卡住其他服务。
- 不用 Docker、直接用 NAS 自带的 ffmpeg 时要注意版本：4.2 读不全小米的分片 MP4。可以下载 ffmpeg 静态版，用 `FFMPEG`、`FFPROBE` 指过去。
