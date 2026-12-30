# LibreTV 自动测活源（点播 + 直播）

每 6 小时自动重建一次的 LibreTV 订阅：从资源站监测数据和社区精选订阅收集候选，**逐个实测接口是否真的返回数据**，只把此刻存活的源写进订阅文件；失效源自动剔除，无需手动维护清单。

## 订阅地址

在 LibreTV「设置 → 数据源 → 数据源订阅」里粘贴任意一条：

**jsDelivr（推荐，国内可直连）**

```text
https://cdn.jsdelivr.net/gh/ppza2/libretv-sources@main/sources.json
```

**GitHub raw（备用；本机 Windows 版 LibreTV 的自动同步脚本使用这个地址）**

```text
https://raw.githubusercontent.com/ppza2/libretv-sources/main/sources.json
```

导入后点播源和 8 个直播源一次性进库。地址固定不变，仓库每 6 小时更新后重新同步即可，不用换链接。

> 如果 LibreTV 不认 `liveSources`，可在「直播源」里单独添加，地址见 `sources.json` 的 `liveSources` 字段或下方「直播源」一节。

## 当前源状态

<!-- STATS:START -->
**最近构建**：2026-12-30 06:50 UTC · 存活 **40** 个点播源 + 8 个直播源 · 剔除 39 个

| 源名 | 接口延迟 | 播放验证 |
| --- | ---: | --- |
| 无尽资源站 | 1080ms | 可播（826ms） |
| 最大资源站 | 630ms | 可播（734ms） |
| 牛牛资源 | 2854ms | 可播（757ms） |
| 360资源站 | 1017ms | 可播（4976ms） |
| 红牛资源站 | 2257ms | 可播（324ms） |
| 鸭鸭资源站 | 1240ms | 可播（792ms） |
| 天涯影视资源站 | 12629ms | 可播（1026ms） |
| JKUN资源站 | 2942ms | 可播（1329ms） |
| 虎牙资源站 | 1541ms | 验证失败 |
| 爱奇艺资源站 | 1524ms | 可播（545ms） |
| 速播资源站 | 3737ms | 验证失败 |
| 光速资源站 | 2807ms | 验证失败 |
| 155资源站 | 2494ms | 验证失败 |
| 茅台资源站 | 4324ms | 可播（945ms） |
| 玉兔资源站 | 1159ms | 可播（849ms） |
| 奥斯卡资源站 | 1139ms | 未深测 |
| 桃花资源站 | 1413ms | 未深测 |
| 越南资源站 | 814ms | 未深测 |
| 小鸡资源站 | 1008ms | 未深测 |
| 滴滴资源站 | 1539ms | 未深测 |
| 番茄资源站 | 1275ms | 未深测 |
| 🎬暴风资源 | 4990ms | 未深测 |
| 无尽资源 | 936ms | 未深测 |
| 无尽资源② | 12512ms | 未深测 |
| 无尽资源③ | 16775ms | 未深测 |
| 最大资源 | 1581ms | 未深测 |
| 闪电资源 | 1209ms | 未深测 |
| 光速资源(hls) | 2706ms | 未深测 |
| 金鹰点播② | 1290ms | 未深测 |
| 金鹰资源(hls) | 442ms | 未深测 |
| 红牛资源(hls) | 1057ms | 未深测 |
| 红牛资源③ | 747ms | 未深测 |
| 虎牙资源 | 3173ms | 未深测 |
| 优质资源 | 1436ms | 未深测 |
| 非凡资源 | 961ms | 未深测 |
| 魔都资源(c) | 2046ms | 未深测 |
| 360资源(镜像) | 912ms | 未深测 |
| 母鸡资源 | 1939ms | 未深测 |
| 母鸡资源(镜像) | 1932ms | 未深测 |
| 母鸡资源(主站) | 2211ms | 未深测 |
<!-- STATS:END -->

完整测活明细（接口延迟、资源数、m3u8 抽样验证、被剔除的源及原因）见 [`report.html`](report.html) 与 [`report.json`](report.json)。

## 测活机制

| 层级 | 做法 | 能判断什么 |
| --- | --- | --- |
| L1 接口探测 | `GET {api}?ac=list`（部分站回退 `?ac=videolist`），要求返回 JSON 且 `list` 非空 | 接口活不活、资源总量 |
| L2 播放验证 | 对存活源里排名前 15 的站：`?ac=detail&pg=1` → 取第一条 m3u8 → 校验 `#EXTM3U` → 下载首个分片 | 接口活 ≠ 能播，这一层验真 |

候选来源（每次构建合并去重）：

- [ziyuanzhan](https://github.com/mylazily/ziyuanzhan) 资源站监测数据（每 6 小时更新，带评分、响应时间、资源量）
- [rss1126/libretv-sources](https://github.com/rss1126/libretv-sources) 人工实测精选订阅
- [haojun19980728-prog/libretv-source-list](https://github.com/haojun19980728-prog/libretv-source-list) 双源合集

## 过滤规则

- **剔除成人/可疑源**：按名称关键词和上游「成人」标签过滤，订阅内 `isAdult` 均为 `false`（需要保留可给脚本加 `--keep-adult`）。
- **剔除失效源**：L1 不通过的源不写入 `sources.json`，只出现在报告的「未通过探测」列表。
- **去重**：按「主机名 + 接口路径」去重。
- **安全阀**：存活源少于 10 个时脚本直接失败退出，不会用残缺结果覆盖已有订阅。

## 直播源

内置 8 条经社区验证的公开直播列表（Guovin、suxuang、YueChan、aptv、IPTV-org、fanmingming、zbds），写在 `sources.json` 的 `liveSources` 中；也可见脚本顶部的 `LIVE_SOURCES`。

## 仓库文件

| 文件 | 说明 |
| --- | --- |
| `sources.json` | LibreTV 订阅文件，直接订阅 |
| `report.html` | 测活看板（延迟 / 资源量 / 播放验证 / 失效原因） |
| `report.json` | 同上，机器可读 |
| `build_sources.py` | 构建脚本，纯标准库无第三方依赖 |
| `.github/workflows/build-sources.yml` | 每 6 小时自动构建并提交结果 |

## 手动运行

```bash
python build_sources.py --deep 15 --timeout 8 --workers 16
```

常用参数：

| 参数 | 作用 |
| --- | --- |
| `--deep N` | 对前 N 个存活源做 m3u8 深度验证 |
| `--timeout 8` | 单请求超时秒数 |
| `--workers 16` | 探测并发数 |
| `--merge URL` | 额外合并一个 LibreTV 订阅，可多次 |
| `--min-rating 4.0` | 只保留上游评分不低于该值的源 |
| `--keep-adult` | 保留成人源（默认剔除） |
| `--no-default-merge` | 只使用上游数据，不合并内置社区订阅 |
| `--no-probe` | 跳过探测，仅做格式转换 |
| `--out DIR` | 输出目录，默认仓库根目录 |

## 说明

- 采集站换域名是常态，源失效后等下一次自动构建剔除即可；本机 LibreTV 里也可以点「批量测活」手动停用。
- 本仓库只做接口可用性实测与整理，不存储、不分发任何影视文件，也不代理任何内容。
- 第三方服务与内容的权利归其权利人所有；公开接口或开源配置不代表取得内容授权，请仅使用获得许可的服务与内容，看剧请支持正版。
