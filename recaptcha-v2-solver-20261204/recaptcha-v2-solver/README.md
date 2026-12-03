# recaptcha-v2-solver

本地 reCAPTCHA v2 求解器，音频优先、图像兜底。仅用于授权测试与研究。

## 两条路径

| 模式 | 引擎 | 实测 (官方 demo, Clash 港台出口) |
|---|---|---|
| `audio` | Camoufox + faster-whisper base.en (CPU) | 1 轮通过, 34.9s (挑战本身约 10s) |
| `image` | Camoufox + YOLO26x (COCO 类) + GroundingDINO-tiny (桥/楼梯/山等) | 2~9 轮, 30~120s, 4x4 动态题偶发失败 |

`auto` 模式先走音频，遇到 Google 封禁音频 ("automated queries") 或失败时回落图像。

## 安装

> 本包不含模型权重和浏览器，下载方式见 [DOWNLOAD.md](DOWNLOAD.md)。

```powershell
pip install -r requirements.txt
$env:HTTPS_PROXY="http://127.0.0.1:7890"; python -m camoufox fetch
```

MS Store 版 Python 注意：`camoufox fetch` 写入的目录会被文件系统虚拟化重定向，
需要把 `AppData\Local\Packages\PythonSoftwareFoundation...\LocalCache\Local\camoufox`
拷回 `AppData\Local\camoufox`，详见 `RUNLOG.md`。

## 使用

```powershell
python solve.py                                   # auto, 官方 demo
python solve.py --mode audio --headless
python solve.py --mode image
python solve.py --sitekey KEY --url https://target/page --json
```

作为库调用：

```python
from solve import solve
res = solve(sitekey, url, mode="auto", headless=True, proxy="http://127.0.0.1:7890")
# {'success': True, 'mode': 'audio', 'token': '03AFcWeA...', 'elapsed': 31.2, 'error': None}
```

环境变量：`V2_PROXY`、`V2_WHISPER_MODEL` (默认 base.en)、`V2_YOLO_WEIGHTS` (默认 yolo26x.pt)。

## 文件

- `solve.py` 统一入口 / 库接口
- `audio_solver.py` 音频路径：点 PLAY 等播完、随机延迟逐字输入、封禁文案检测
- `v2_solver.py` 图像路径：繁简归一化、动态模式行为识别、"选更���"降阈值重检
- `RUNLOG.md` 全部实跑记录与本机踩坑

## 已知限制

- 访问 Google 需要代理；代理出口决定题目语言（已覆盖简体/繁体/英文）。
- 图像路径未覆盖类别：十字路口以外的少见类别会 reload 换题。
- 音频封禁与浏览器指纹 / IP 信誉相关，连续高频调用后可能触发。
