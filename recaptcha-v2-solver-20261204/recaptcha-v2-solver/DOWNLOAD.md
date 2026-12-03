# 资源下载说明

本包只有代码，不含模型权重和 Camoufox 浏览器。首次运行前按本文下载一次即可，合计约 2.3 GB。

## 1. 安装依赖

实测环境：Windows 11 / Python 3.13。

```bash
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt --extra-index-url https://download.pytorch.org/whl/cpu
```

torch 和 torchvision 必须从同一个 CPU 源成对安装，否则运行时会报
`operator torchvision::nms does not exist`。

## 2. 需要下载的资源

| 资源 | 大小 | 来源 | 存放位置 | 用途 |
|---|---|---|---|---|
| `yolo26x.pt` | 119 MB | [GitHub ultralytics/assets v8.4.0](https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26x.pt) | 本目录，与 `solve.py` 同级 | 图像模式目标检测 |
| `grounding-dino-tiny` | 689 MB | [HuggingFace IDEA-Research/grounding-dino-tiny](https://huggingface.co/IDEA-Research/grounding-dino-tiny) | 自动进 HF 缓存 `~/.cache/huggingface/hub` | 图像模式开放类别检测（桥、楼梯、人行横道等） |
| `faster-whisper-base.en` | 148 MB | [HuggingFace Systran/faster-whisper-base.en](https://huggingface.co/Systran/faster-whisper-base.en) | 自动进 HF 缓存 `~/.cache/huggingface/hub` | 音频模式转写 |
| Camoufox 浏览器 | 约 1.33 GB | [GitHub daijro/camoufox releases](https://github.com/daijro/camoufox/releases) | Windows `%LOCALAPPDATA%\camoufox`，Linux `~/.cache/camoufox` | 两种模式共用的浏览器 |

以上地址和大小为 2026-12-04 核对的结果。

## 3. 一键预下载（推荐）

在本目录下依次执行：

```bash
# 浏览器：同时会带上 GeoIP 库（54 MB）、指纹模型和 uBlock 插件
python -m camoufox fetch
python -m camoufox path        # 打印浏览器安装位置，确认上一步成功

# 三个模型
python -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8'); print('whisper ok')"
python -c "from ultralytics import YOLO; YOLO('yolo26x.pt'); print('yolo ok')"
python -c "from transformers import AutoProcessor, AutoModelForZeroShotObjectDetection as M; AutoProcessor.from_pretrained('IDEA-Research/grounding-dino-tiny'); M.from_pretrained('IDEA-Research/grounding-dino-tiny'); print('dino ok')"
```

两步顺序不能反：`camoufox fetch` 要等 `camoufox[geoip]` 装好后才会下载 GeoIP 库。

不预下载也可以直接运行，缺少的文件会在首次用到时自动下载。但下载发生在挑战进行中，
容易把挑战拖到超时，所以建议先按上面下好，尤其是图像模式。

## 4. 手动下载（可选）

HuggingFace 访问不畅时，可以先设置镜像再执行第 3 节的命令：

```bash
# PowerShell
$env:HF_ENDPOINT="https://hf-mirror.com"
# bash
export HF_ENDPOINT=https://hf-mirror.com
```

`yolo26x.pt` 也可以直接用第 2 节的链接下载，再放到本目录。

## 5. 注意事项

- **在本目录下运行。** `yolo26x.pt`、`debug_screenshots/`、`debug_audio/` 都按当前工作目录查找。
  权重放在别处时，用环境变量 `V2_YOLO_WEIGHTS` 指定完整路径。
- **MS Store 版 Python 运行 `camoufox fetch` 后要手动拷贝一次。** 它写入的目录会被重定向到
  `AppData\Local\Packages\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\LocalCache\Local\camoufox`，
  需要把整个目录拷回 `AppData\Local\camoufox`，否则启动浏览器时报 `executable doesn't exist`。
  用 python.org 的安装包没有这个问题。详见 `RUNLOG.md`「本机环境三大坑」。
- **GeoIP 库会自动更新。** 使用代理运行时，库的数据超过 8 天会自动重新下载（54 MB，来自 GitHub）。
- **换 whisper 模型。** 默认 `base.en`，可通过环境变量 `V2_WHISPER_MODEL` 更换，更换后新模型同样会自动下载。
