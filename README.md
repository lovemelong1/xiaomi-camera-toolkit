# xiaomi-camera-toolkit

面向 NAS / Docker 的小米摄像头录像处理工具：自动识别各种小米录像的目录和文件名格式，每天把一天的录像**合并成一个全天视频**，再生成一段**延时摄影**，最后按保留天数清理源文件。

适合这类场景：小米摄像头的录像按分钟、按小时、按 128MB 一段不停堆在 NAS 上，一天几十 GB，翻起来也麻烦。用了这个工具以后，每天得到：

- `日期录像/YYYYMM/YYYYMMDD.mp4`：全天合并，默认约 1GB、24 分钟看完一整天
- `延时摄影/YYYYMM/YYYYMMDD.mp4`：20 秒、1080p 的流畅延时摄影

## 功能

- 自动识别 3 类小米录像格式，可以混在同一个目录里，多台摄像头、双通道摄像头自动分开输出
- 全天合并有 3 种模式：只解码关键帧（快，低功耗 NAS 也跑得动）、完整转码、无损拼接
- 延时摄影有 2 种模式：从全天合并视频取帧的流畅版，或直接从源录像抽 30 帧的快速版
- 录像晚到、同步不完整时自动等待和补生成；合并中断可以断点续跑
- 实时进度文件、坏片段自动跳过、低优先级运行不影响 NAS 其他服务
- Docker 一次性运行或常驻每天定时运行

## 支持的录像格式

| 格式名 | 例子 | 常见来源 |
| --- | --- | --- |
| `flat_interval` | `XiaomiCamera_00_<SN>/00_20260630000514_20260630001718.mp4` | 较新的摄像头存到 NAS（SMB），每段约 128MB，文件名是开始和结束时间 |
| `flat_interval`（双通道） | `XiaomiCamera_01_<SN>/0/…`、`XiaomiCamera_01_<SN>/1/…` | 双摄像头型号，`0`、`1` 各是一个画面，分别输出 |
| `hourly_epoch` | `2026032013/00M43S_1768395643.mp4` | 每分钟一个文件，按小时建文件夹：SD 卡、`MIJIA_RECORD_VIDEO/` |
| `hourly_epoch`（设备目录） | `xiaomi_camera_videos/607ea4aade93/2026032013/00M43S_1768395643.mp4` | 老款摄像头存到 NAS，外层是摄像头 MAC |
| `minute_epoch` | `xiaomi_camera_videos/01M28S_1787040088.mp4` | 分钟文件没有小时文件夹，按文件名里的 Unix 时间戳换算成本地时间 |

- 小时文件夹格式里，`MMmSSs` 是当地时间的分秒，后面的数字是 UTC 时间戳；大小写都能识别。`NN_开始_结束` 里的时间按当地时间处理。
- 认不出的文件会被忽略，不会删除。
- 隐藏文件夹、群晖的 `@eaDir` 和 `#recycle` 会跳过；输出目录放在输入目录里面也没关系，会自动排除。
- 最近 30 分钟内还在变化的文件（摄像头可能正在写）先不处理，留到下次（`MIN_AGE_MIN`）。

### 验证情况

| 格式 | 真实录像实测 | 生成的模拟录像测试 |
| --- | --- | --- |
| `flat_interval`，4K HEVC + Opus，128MB 分片 MP4 | ✅ 同样的合并方式已在 NAS（Celeron J1900）上每天运行，本版本也用真实录像测过 | ✅ |
| `hourly_epoch`（设备目录） | 🟡 文件名识别已在真实录像上用过；当前版本的合并还没有真实录像测试 | ✅ H.264 + A-law |
| `flat_interval` 双通道 | ⬜ 还没有真实样本 | ✅ |
| `minute_epoch` | ⬜ 还没有真实样本 | ✅ |

模拟测试覆盖了小米摄像头常见的编码组合：HEVC + Opus（新款）、HEVC + A-law、H.264 + A-law（老款）。还覆盖了坏文件、正在写入的文件和多台摄像头。

如果你的摄像头型号不在“已实测”里，欢迎在 Issue 里贴出目录结构和 `ffprobe` 信息，跑通或跑不通都很有帮助。

### 多台摄像头

工具按“录像所在的文件夹”区分摄像头（相对于 `INPUT_DIR`）：

- 只有一台摄像头时，输出就是 `延时摄影/YYYYMM/YYYYMMDD.mp4`
- 有多台时，每台一个子文件夹，例如 `延时摄影/XiaomiCamera_01_<SN>_1/YYYYMM/YYYYMMDD.mp4`，不同摄像头的画面不会混在一起

## 快速开始

```bash
docker build -t xiaomi-camera-toolkit .

# 先演练：只打印计划，不生成也不删除
docker run --rm \
  -v /volume1/xiaomi/XiaomiCamera_00_XXXX:/data/input \
  -v /volume1/xiaomi/合并小米录像:/data/output \
  -e DRY_RUN=true \
  xiaomi-camera-toolkit

# 处理某一天
docker run --rm \
  -v /volume1/xiaomi/XiaomiCamera_00_XXXX:/data/input \
  -v /volume1/xiaomi/合并小米录像:/data/output \
  -e TARGET_DAY=20260701 \
  xiaomi-camera-toolkit
```

## 常驻每天运行

修改 `docker-compose.yml` 里的两个挂载路径，然后：

```bash
docker compose up -d --build
docker logs -f xiaomi-camera-toolkit
```

默认每天 06:00 运行，处理前一天，同时回头检查最近 7 天：

1. 某天还没生成，或者源录像后来又补进来了，就生成或重建
2. 某天录像还没同步完整（最后一段没到次日 00:00），先等着；超过 `SETTLE_DAYS`（默认 3 天）仍不完整，就按现有录像生成
3. 先做全天合并，再用合并好的视频做流畅版延时摄影
4. 如果开启了删除，超过 `KEEP_DAYS` 天、并且两种输出都已生成的源录像才删除

合并进度实时写在 `OUTPUT_DIR/合并进度.txt`。

## 全天合并（`MERGE_MODE`）

| 模式 | 做法 | 速度 | 大小（一天，4K 源） | 适合 |
| --- | --- | --- | --- | --- |
| `keyframe`（默认） | 每段只解码关键帧（小米约每 5~6 秒一个），缩到 1080p、H.264、10 帧/秒 | Celeron J1900 约 35 分钟/天 | 约 1GB，24 分钟看完 | 低功耗 NAS、快速回看 |
| `encode` | 完整转码到 `MERGE_WIDTH`，原速，保留声音 | 很慢，需要强 CPU | 取决于 `MERGE_CRF` | 需要原速、原声的回放 |
| `copy` | 不转码，直接无损拼接，声音转成 AAC | 最快，主要看硬盘速度 | 和源文件一样大 | 只想把碎片拼成一天，不在乎空间 |

- `keyframe` 和 `encode` 是逐段处理：每段做完单独保存（`OUTPUT_DIR/.merge-work/`），中途停掉，下次接着做。
- 损坏、读不出的片段会跳过；坏片段超过 10% 时这一天先不出成片，等下次再试。
- `copy` 要求同一天的片段编码和分辨率一致（同一台摄像头一般都满足）。
- 小米录像是分片 MP4，**需要 ffmpeg 5 以上**；ffmpeg 4.2（群晖自带的就是这个版本）只能读到开头。Docker 镜像里的 ffmpeg 满足要求；不用 Docker 时可以用 `FFMPEG`、`FFPROBE` 指定新版路径。

## 延时摄影（`TIMELAPSE_MODE`）

| 模式 | 做法 | 输出 |
| --- | --- | --- |
| `smooth`（默认） | 从全天合并视频均匀取约 600 帧，30 帧/秒 | 20 秒、1080p、约 30MB，限码率 15Mbps |
| `frames` | 直接从源录像抽 30 帧，3 帧/秒，不需要全天合并 | 10 秒、1280 宽、几 MB |

- `smooth` 配合 `MERGE_MODE=keyframe` 效果最好。还没有全天合并视频时，会先出一个 `frames` 版本，等合并完成后自动换成流畅版。
- 码率上限是为了让文件小于常见聊天机器人的 50MB 发送限制，可用 `SMOOTH_MAXRATE_MBIT` 调整。
- `frames` 模式按时段加权抽帧，0-6 点权重 0.2、6-18 点 1.0、18-24 点 0.5：白天多抽，夜里少抽。目标时间前后 `MAX_GAP_MIN` 分钟内没有录像就跳过这一帧，不会重复同一个画面。

## 主要配置

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `INPUT_DIR` / `OUTPUT_DIR` | `/data/input` / `/data/output` | 源录像和输出目录 |
| `MODE` | `both` | `both`、`merge-day`（只合并）、`timelapse`（只延时摄影） |
| `MERGE_MODE` | `keyframe` | `keyframe`、`encode`、`copy` |
| `TIMELAPSE_MODE` | `smooth` | `smooth`、`frames` |
| `RUN_MODE` | `once` | `once` 跑一次，`scheduler` 常驻 |
| `SCHEDULE_TIME` | `06:00` | 常驻模式每天运行时间 |
| `TARGET_LAG_DAYS` | `1` | 常驻模式处理几天前，1 = 昨天 |
| `TARGET_DAY` | 空 | 只处理指定的一天，`YYYYMMDD` |
| `DELETE_SOURCE` / `KEEP_DAYS` | `false` / 空 | 是否删除源录像、保留最近几天 |
| `DAILY_KEEP_DAYS` | 空 | 全天合并视频只保留最近几天，空 = 永久 |
| `TZ` | `Asia/Shanghai`（compose） | 时区，影响定时和时间戳换算 |

全部配置见 [docs/配置说明.md](docs/配置说明.md)。

## 本地运行和测试

需要 Python 3.11+ 和 ffmpeg：

```bash
PYTHONPATH=. python3 -m xiaomi_camera_toolkit --input /path/to/videos --output /path/to/out --dry-run
PYTHONPATH=. python3 -m unittest discover -s tests
```

测试会用 ffmpeg 生成几段假录像，把各种格式、各种模式完整跑一遍；没有 ffmpeg 时这部分测试会跳过。

## 文档

- [NAS 部署指南](docs/NAS部署指南.md)
- [配置说明](docs/配置说明.md)
- [常见问题](docs/常见问题.md)

## License

MIT
