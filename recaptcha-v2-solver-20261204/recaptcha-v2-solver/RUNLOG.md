# reCAPTCHA v2 solver 实测记录

## 2026-09-21 GitHub Actions 批次: audio×10 + image×10 (run 35585945153, stability/gh_35585945153/)

```
workflow: .github/workflows/stability.yml  (gh workflow run stability.yml -f runs=10)
runner:   ubuntu-latest 2 核 / 7.8G (私有仓库标准规格), 出口 Azure 美国 IP 20.171.125.215, 直连无代理, xvfb 有头
audio:    9/10 ✅  elapsed mean 22.5s (21.2~23.7, sd 0.9)  挑战 15.3s  全部 1 轮
          run1 一开场就被 Google 限流 "your computer or network may be sending automated queries",
          同一 IP 后 9 次全通过 → 限流是首个 session 级, 不是 IP 级
image:    5/10 ✅  成功的 elapsed mean 123.7s (84.6~206.4)  轮次 6~19
          5 次失败全部是 200s 挑战超时, 超时瞬间都还在正常循环 (最后一轮起点 199~212s), 不是卡死
本地对照: audio 10/10 34.5s | image 9/10 97.4s (见下一节)
```

GA 上 image 变差的原因是 IP 信誉 + 慢 CPU, 不是识别质量:
- Google 对美国数据中心 IP 明显加难: 动态题 59 轮 (本地 17), 死局强刷 9 次 (本地 2), "选更多" 10 次 (本地 6);
  4x4 静态题连续换题 (motorcycles 20 轮、buses 11 轮全是 "过了但再来一题")。
- 2 核 runner 每轮截图+推理: YOLO 5.6s (本地 4.1s), DINO 14.7s (本地 9.0s); 且英文题里 crosswalks/stairs/tractors
  走 DINO 的轮次 29 (本地 9)。15 轮 × 6~15s 就是 200s。
- 动态等待 bug (见下节) 在 GA 39 次共 279s, 每次 7.2s (本地 16.8s, runner 上 evaluate 更快所以迭代少)。
- 类别全部命中, 0 次 "不支持类别"; 新出现 tractors (已有映射), 措辞 "a fire hydrant" / "fire hydrants" 都命中。

下一步建议 (按收益): 1) 修动态等待计时 (省 ~30s/run); 2) GA 上 solve_timeout 提到 400s 复测
(`-f solve_timeout=400 -f hard_timeout=520 -f 'modes=["image"]'`); 3) 4x4 连续换题时考虑 reload 换类别。

首次 GA 运行 (35584587069) 因 torchvision 与 CPU torch 不配对全部崩溃, 已修: torch+torchvision 同一 CPU 索引安装,
加 import smoke test 步骤。

## 2026-09-21 本地 GA 稳定性批次: audio×10 + image×10 (stability/ga_20260921/)

```
工具:   stability_test.py (每次独立子进程 + 新浏览器, 逐行时间戳日志, 产物按 run 归档)
条件:   官方 demo, 有头, Clash 港台出口 (繁体题为主, run3 英文), 两次间隔 5s, 批次共 28.8 min
audio:  10/10 ✅  elapsed mean 34.5s (30.1~49.2)  挑战 mean 19.2s  全部 1 轮  0 次封禁
image:   9/10 ✅  elapsed mean 97.4s (67.4~152.5)  挑战 mean 78.1s  轮次 5~10
```

时间分解 (中位数): 进程启动→模型就绪 audio 12s / image 19s, 浏览器启动 5.5s, 页面加载→点击 3~4s,
挑战 audio 19s / image 76s。image 的挑战阶段是唯一大头。

**发现: 动态题等待循环计时错误, 等待被放大 7 倍, 直接导致 image run1 失败**
- `v2_solver.py` 动态等待循环 (约 L756~805): 每次迭代真实睡眠 `time.sleep(1)` + `time.sleep(0.2)` + 一次 evaluate,
  但 `waited` 只累加 0.2。日志报 "等待了 1.4s" 的地方墙钟实测 10.0s (16 次全部如此);
  声明的 20s 上限实际 = 122.3s (run1 第 5 轮实测)。
- 本批次 16 次动态等待共花 269s, 按报告值本应 40s; 平均每个 image run 白等 ~27s。
- run1 失败链: 第 5 轮点消防栓 [9] → 等待 122s 期间挑战过期/iframe 位移 (第 6 轮 box y=-12341, 截图全黑,
  质量 0/0/0) → YOLO 空 → 提交 → 200s solve timeout。修好计时后该 run 还有 100s+ 可用。
- 修法: `waited` 改为墙钟 (`time.time() - t_wait_start`), 并去掉 evaluate 后的 `time.sleep(1)`。
- RUNLOG 之前记的 "动态题每题 ~8s" 就是这个 bug 的表现。

其他观察:
- 音频路径极稳: 转写 1.2~1.4s, 每条音频 4~5s, 转写文本全部一次被接受; 连续 10 次未触发 "automated queries"。
  audio run1 的 elapsed 36s 但 wall 88s 是首次冷启动 (whisper 模型 55s 才就绪), 之后稳定在 11~12s。
- image 类别分布 (轮次): 消防栓 15, 汽車 13, 電單車 9, 單車 8, 斑馬線 5, 巴士 3, motorcycles 3, 交通燈/traffic lights 4,
  橋 2, 樓梯 1, 十字路口 1。无 "不支持类别" reload (十字路口已覆盖)。
- 动态题 (消防栓/汽車 的 dyn) 是轮次大头: 17 轮动态 / 77 轮总。同一道动态题平均要 3~5 轮才清完。
- "选更多" 6 次, 其中 單車 3x3 2 次、消防栓 4x4 2 次、橋 1 次、斑馬線 1 次; 降阈值重检 4 次, 死局强刷 2 次。
- 无头模式本批次未测 (全部有头)。

## 2026-09-21 音频挑战首跑成功 (audio_solver.py, audio2.log)

```
方案:   faster-whisper base.en (CPU int8) 本地转写, 复用 Camoufox + Clash 代理
结果:   ✅ 成功, 耗时 34.9s, token 2425 字符, 1 轮一次通过
转写:   'Waterproof full cloud.' (1.2s), 音频 4.6s
流程:   点复选框 → #recaptcha-audio-button → 取 a.rc-audiochallenge-tdownload-link
        → page.request.get 下载 → whisper → 点 PLAY 等播完 → 随机延迟逐字输入 → 验证
```

- audio1.log 失败原因: 父类 __init__ 加载 YOLO+DINO, 且 whisper 模型在拿到音频后才首次下载 → 挑战过期。
  已修: AudioSolver 不加载视觉模型, whisper 在开浏览器前加载, 代理写入 HF 下载环境变量。
- 音频路径 34.9s 里浏览器启动 + 页面加载占大头, 挑战本身约 10s。
- 待观察: 连续多次后 Google 是否封禁音频 ("automated queries"), 脚本已检测该文案并抛 RuntimeError。
- 运行: `python audio_solver.py --proxy http://127.0.0.1:7890` (模型 V2_WHISPER_MODEL, 默认 base.en)

## 2026-09-21 YOLO26x 连跑三次 (run5~7.log, 截图在 shots_run5~7/)

| run | 轮次 | 耗时 | 题目序列 |
|---|---|---|---|
| 5 | 9 | 65.7s | 單車(4x4)×2 → 電單車(4x4) → 巴士(4x4) → 樓梯(4x4, DINO) → 十字路口(不支持, reload) → 巴士(3x3) ✅ |
| 6 | 4 | 49.2s | 消防栓 [0,4,6] "选更多" → 消防栓 检出 0 个 "选更多" → 橋(DINO) [3,5,6] ✅ |
| 7 | 7 | 63.7s | motorcycles(4x4)×4 → bicycles(4x4) → bridges(3x3, DINO) ✅ (代理出口变为英文) |

观察:
- 4x4 "方塊/squares" 模式 Google 会连续换题, 一次会话要过 4~5 道, 是耗时大头 (每题 ~8s)
- 繁简归一化对 單車/電單車/巴士/樓梯/消防栓/橋 全部命中, 英文题目也正常
- 新未覆盖类别: **十字路口 / intersection** → 需加 CATEGORY_MAPPING + GROUNDING_PROMPTS
- run6 消防栓第 2 轮 YOLO 检出 0 个却仍"选更多" → 应对"选更多"降阈值重检 (待改进第 2 项再次验证)
- run5 第 1 轮 "验证窗口未找到" 属于正常等待, 不计入

## 2026-09-21 切换 YOLO26x 复测 (run4.log)

```
改动:   YOLO 权重改为 yolo26x.pt (可用环境变量 V2_YOLO_WEIGHTS 覆盖), ultralytics 8.4.157
结果:   ✅ 成功, 耗时 29.7s, token 2382 字符, 仅 2 轮 (一次提交即过)
```

- 第 1 轮: "汽車" → 汽车 → YOLO26 检出 5 car + 1 truck (conf 0.27~0.74) → 点 [0,4,5,7], 直接通过
- 离线对比 (run3 两张 crop, CPU): yolo11x 与 yolo26x 类别/置信度基本一致, 单图均约 600ms;
  yolo26 为 NMS-free 端到端, 重叠框明显更少 (25 → 21 个框)
- 注意: 29.7s 之所以快, 主因是 YOLO 分支比 GroundingDINO 快且一轮通过, 不完全归功于 26 版

## 2026-09-21 繁简归一化后复测 (run3.log)

```
改动:   v2_solver.py 新增 TC_PHRASE_MAP / TC_CHAR_MAP / normalize_zh(),
        get_category_info 与主循环 text_str 均先做繁→简归一化
结果:   ✅ 成功, 耗时 66.1s, token 2446 字符, 仅 3 轮 (run1 为 10 轮)
```

- 第 1 轮: "橋" → 桥 → GroundingDINO "bridge. overpass." 点 [1,3], Google 提示"选更多"
- 第 2 轮: 补检出 [2,1] 置信度 0.311 → 点 [7], 通过
- 第 3 轮: 复选框打钩
- 耗时没按预期降到 30s: 模型加载 + 页面加载占大头, 挑战本身只 2 轮。
  两次实跑都出现"首轮漏一个低置信格子 → 选更多 → 补点"的模式
  (run1 漏 0.268, run3 漏 0.311 附近), 建议对"选择更多"反馈做降阈值(0.2)重检。

## 2026-09-21 官方 demo 首跑成功

```
目标:   https://www.google.com/recaptcha/api2/demo
sitekey: 6Le-wvkSAAAAAPBMRTvw0Q4Muexq9bi0DJwx_mJ-
代理:   http://127.0.0.1:7890 (Clash, HK/台湾出口 → 挑战文本为繁体中文)
结果:   ✅ 成功, 耗时 74.8s, token 2425 字符 (第 10 轮循环通过)
        复选框 aria-checked=true, Google 服务端接受挑战应答
日志:   run1.log
截图:   debug_screenshots/full_8.png 等
```

过程分解：
- 第 1~7 轮: 挑战类别为繁体(橋/電單車/交通燈), CATEGORY_MAPPING 只有简体关键词,
  全部走了 reload 换题 —— 白白消耗 7 轮
- 第 8~9 轮: 山峰或山 (匹配"山") → GroundingDINO "mountain. hill."
  第 8 轮点击 [3,4] 后 verify 报"请选择更多", 第 9 轮补点 [8]
- 第 10 轮: verify 通过, 复选框打钩, 取到 token

## 本机环境三大坑（已修复, 记录防止重踩）

1. **MS Store Python 文件系统虚拟化**
   python 写 `AppData\Local\camoufox` 被重定向到
   `AppData\Local\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\...`
   而 playwright driver 子进程读真实路径 → "executable doesn't exist"。
   修复: 把虚拟化目录整个 `cp -r` 回真实路径（已做, 1.9G）。
   后续 `camoufox fetch` 升级版本后需要再拷一次。

2. **Windows 窗口遮挡节流 → 输入派发延迟 6~120 秒**
   Firefox 在 Windows 上对被遮挡/后台窗口做渲染节流,
   Playwright 输入管线等合成器确认, 每次鼠标操作从 6s 恶化到 120s,
   locator click 30s 超时必然失败。
   修复: `firefox_user_prefs={'widget.windows.window_occlusion_tracking.enabled': False}`
   修复后单次点击 0.02s。

3. **locator click 协议派发卡死（与坑 2 相关但不完全相同）**
   anchor 的 locator click 即使元素 visible/stable 也卡到超时。
   v2_solver._click_anchor 已内置降级链:
   locator click(8s) → bounding_box → raw page.mouse.click (trusted 事件)。

## 待改进（按收益排序）

1. ~~**繁体关键词覆盖**~~ — 已修复 (normalize_zh), run3 首轮即命中。
2. **"选择更多"后降阈值重检** — 两次实跑首轮都漏掉 0.27~0.31 的格子, 白花一轮。
2. YOLO 分支无置信度门槛（默认 0.25 全收）。
3. 检测框中心点映射格子 → 应改为框-格重叠率(IoU)映射, 覆盖"部分出现"目标。
4. GroundingDINO prompt 按类别精确选取, 避免 "palm tree. taxi. yellow cab." 式拼接误检。
5. 同类连续 N 次失败熔断 → 主动 reload 换类别。

## 运行方式

```powershell
cd C:\Users\wdnmd\Documents\recaptcha\recaptcha-v2-solver
python v2_solver.py --proxy http://127.0.0.1:7890           # 有头(默认)
python v2_solver.py --headless --proxy http://127.0.0.1:7890  # 无头
```

模型权重: yolo11x.pt 在本目录, grounding-dino-tiny 在 HF 缓存(~/.cache/huggingface)。
首次下载需走代理: HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7890。
